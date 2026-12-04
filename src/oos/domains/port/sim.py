"""Stochastic discrete-event twin of the terminal (higher fidelity than the planning model).

What the simulator models that the optimiser does not:
  * ETA errors (heavy-tailed, Student-t), stochastic QC cycle times, crane interference
  * every container move as an AGV job: empty travel to the crane, loaded travel to the yard
  * lane congestion (travel slows when many AGVs head to the same block)
  * yard cranes (ASCs) as queues whose service slows as block utilisation rises (rehandling)
  * yard background gate flow (trucks), batteries, a charger depot with limited chargers
  * QC breakdowns from conditional Weibull clocks (age-dependent), repair times
  * operator-style berth execution: each berth serves its planned vessels, taking the *arrived* vessel
    with the earliest planned start (a delayed vessel does not block one that is already waiting)

Aggregation: ``agg`` > 1 simulates "units" of ``agg`` containers / AGVs (a scale model) to trade
fidelity for speed. All KPIs are reported in real units.

Randomness uses keyed streams (common random numbers): e.g. ("eta", vessel), ("cycle", vessel),
("qc_fail", crane), ("asc", block), ("gate", block), ("agv", agv). Two plans run with the same seed see the
same arrivals, the same crane failure clocks and the same per-move handling times.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field

import numpy as np

from ...kernel.des import Environment, Event, Resource, Store
from ...kernel.rng import Streams, lognormal_from_mean_cv, weibull_residual
from ...kernel.types import Plan
from .model import TerminalState, Vessel


@dataclass(eq=False)
class _AGV:
    id: str
    x: float
    y: float
    battery: float
    cap_kwh: float
    charging: bool = False
    t_busy: float = 0.0
    t_arrive: float = 0.0


@dataclass(eq=False)
class _QC:
    id: str
    zone: str
    rate: float
    k: float
    lam: float
    age: float
    mttr: float
    ttf_age: float = 0.0
    op_h: float = 0.0

    def hazard(self) -> float:
        return (self.k / self.lam) * (max(self.age, 1e-6) / self.lam) ** (self.k - 1)


@dataclass(eq=False)
class _Block:
    id: str
    x: float
    y: float
    cap: float
    occ: float
    asc: Resource
    asc_mph: float
    bg: float
    heading: int = 0


@dataclass(eq=False)
class _Call:
    v: Vessel
    berth: str
    cranes: int
    yard: str
    planned_start: float
    arrival: float
    agv_level: float = 1.0
    next_disc: int = 0
    next_load: int = 0
    handled: int = 0
    total: int = 0
    active_cranes: int = 0
    berth_start: float | None = None
    depart: float | None = None
    done_ev: Event | None = None
    crane_reqs: list = field(default_factory=list)


def nearest_chooser(tx: float, ty: float, min_batt: float = 0.06):
    def choose(items):
        best, bd = None, math.inf
        for i, a in enumerate(items):
            if a.battery < min_batt:
                continue
            d = abs(a.x - tx) + abs(a.y - ty)
            if d < bd:
                best, bd = i, d
        return best

    return choose


def healthiest_chooser(items):
    return min(range(len(items)), key=lambda i: (items[i].hazard(), items[i].id)) if items else None


class PortSim:
    def __init__(self, st: TerminalState, plan: Plan, seed: int, agg: int = 1, dispatch_policy=None,
                 enforce_agv_level: bool = False, log: bool = False):
        self.st, self.plan, self.p, self.agg = st, plan, st.params, max(1, int(agg))
        # optional operations logs (crane moves, AGV trips, charging, yard snapshots, crane failures)
        self.logs: dict[str, list] | None = (
            {"crane_moves": [], "agv_trips": [], "charging": [], "yard_snapshots": [], "qc_failures": []} if log else None)
        # False: planned AGV level is the planner's assumption; the dispatcher shares AGVs freely (default)
        self.enforce_agv_level = enforce_agv_level
        self.S = Streams(seed)
        self.env = Environment(start=st.now)
        self.dispatch_policy = dispatch_policy
        self.k = {  # accumulators
            "qc_idle_min": 0.0, "agv_empty_km": 0.0, "agv_loaded_km": 0.0, "rehandle": 0.0, "asc_moves": 0,
            "qc_moves": 0, "qc_failures": 0, "risk": 0.0, "charge_peak": 0, "yard_peak": 0.0, "charge_events": 0,
        }
        self._build()

    # ------------------------------------------------------------------------------------------
    def _build(self):
        st, p, env, A = self.st, self.p, self.env, self.agg
        self.blocks = {
            b.id: _Block(b.id, b.x, b.y, b.capacity_teu, b.occupancy_teu, Resource(env, b.n_asc), b.asc_mph,
                         b.bg_teu_per_h)
            for b in st.blocks
        }
        self.yard_peak = max(b.occ / b.cap for b in self.blocks.values())
        # AGV units: agg real AGVs per unit
        n_units = max(1, round(len(st.agvs) / A))
        units = []
        for i in range(n_units):
            group = st.agvs[i * A:(i + 1) * A] or [st.agvs[-1]]
            units.append(_AGV(group[0].id, group[0].x, group[0].y, float(np.mean([g.battery for g in group])),
                              group[0].capacity_kwh))
        policy = self.dispatch_policy
        self.pool = Store(env, [], policy=policy) if policy else Store(env, [])
        self.chargers = Resource(env, max(1, round(st.n_chargers / A)))
        self.charging_now = 0
        self.depot = st.depot
        holds = set(self.plan.extras.get("holds", []))
        self.zone_store = {z: Store(env, []) for z in st.zones}
        for zs in self.zone_store.values():
            zs.policy = self._zone_policy
        for q in st.qcs:
            sq = _QC(q.id, q.zone, q.rate_mph, q.weibull_k, q.weibull_scale_h, q.age_h, q.mttr_min)
            rng = self.S.get("qc_fail", q.id)
            if q.id in holds:
                sq.age = 0.0
                sq.ttf_age = weibull_residual(rng, sq.k, sq.lam, 0.0)
                env.process(self._release_later(sq, q.inspection_min))
            else:
                sq.ttf_age = sq.age + weibull_residual(rng, sq.k, sq.lam, sq.age)
                if q.down_until is not None and q.down_until > st.now:
                    env.process(self._release_later(sq, q.down_until - st.now))
                else:
                    self.zone_store[q.zone].items.append(sq)
        # calls
        by = self.plan.by_key()
        self.calls: dict[str, _Call] = {}
        for v in st.vessels:
            if v.status == "done" or v.id not in by:
                continue
            a = by[v.id]
            if v.status == "berthed":
                arrival = v.arrived_at if v.arrived_at is not None else st.now
            else:
                r = self.S.get("eta", v.id)
                err = r.standard_t(3) / math.sqrt(3.0) * v.eta_sd_min
                arrival = max(st.now, v.eta + err)
            c = _Call(v, a.option["berth"], int(a.option["cranes"]), a.option["yard"], a.start, arrival,
                      float(a.option.get("agv_level", 1.0)))
            disc_done = min(v.moves_done, v.moves_discharge)
            c.next_disc = int(math.ceil(disc_done / A))
            c.next_load = int(math.ceil(max(0, v.moves_done - v.moves_discharge) / A))
            c.total = int(math.ceil(v.moves_discharge / A)) + int(math.ceil(v.moves_load / A))
            c.handled = c.next_disc + c.next_load
            c.done_ev = env.event()
            self.calls[v.id] = c
        # AGVs: low battery units start by charging
        for u in units:
            if u.battery < p.battery_low:
                env.process(self._charge(u))
            else:
                self.pool.items.append(u)
        for bid in {c.berth for c in self.calls.values()}:
            env.process(self._berth(bid))
        for b in self.blocks.values():
            env.process(self._gate(b))
        if self.logs is not None:
            env.process(self._sampler())
        demand = self.plan.extras.get("agv_demand")
        self.demand = None
        if demand and demand.get("profile"):
            self.demand = (float(demand["t0"]), float(demand["dt"]), np.array(demand["profile"], dtype=float))
        self.charging_cfg = self.plan.extras.get("charging", {"policy": "threshold"})

    def _zone_policy(self, getters, items):
        if not getters or not items:
            return None
        return 0, healthiest_chooser(items)

    def _release_later(self, q: _QC, delay: float):
        yield self.env.timeout(delay)
        self.zone_store[q.zone].put(q)

    # ------------------------------------------------------------------------------------------
    def _berth(self, bid: str):
        env, p = self.env, self.p
        pending = sorted((c for c in self.calls.values() if c.berth == bid),
                         key=lambda c: (c.v.status != "berthed", c.planned_start))
        while pending:
            arrived = [c for c in pending if c.arrival <= env.now + 1e-9]
            if not arrived:
                yield env.timeout(min(c.arrival for c in pending) - env.now)
                continue
            c = min(arrived, key=lambda c: (c.v.status != "berthed", c.planned_start))
            pending.remove(c)
            yield env.process(self._serve(c))
            if pending:
                yield env.timeout(p.berth_gap_min)

    def _serve(self, c: _Call):
        env, p = self.env, self.p
        c.berth_start = env.now if c.v.status != "berthed" else (c.v.berthed_at or env.now)
        if c.v.status != "berthed":
            yield env.timeout(p.mooring_min)
        zone = self.st.berth(c.berth).zone
        if c.handled < c.total:
            for _ in range(c.cranes):
                ev = self.zone_store[zone].get()
                c.crane_reqs.append(ev)
                env.process(self._crane_slot(c, ev, zone))
            yield c.done_ev
        # cancel crane requests that were never granted
        zs = self.zone_store[zone]
        zs.getters = [(e, ctx) for (e, ctx) in zs.getters if e not in c.crane_reqs]
        yield env.timeout(p.unmooring_min)
        c.depart = env.now

    def _prefetch(self, c: _Call) -> tuple[int, int]:
        """AGV jobs a crane keeps in flight: enough to cover the *fetch* leg (empty run to the crane for
        discharge; run to export block + yard-crane pick + loaded run for load), plus one buffer. Delivery
        legs are not prefetched, so total AGVs per crane ~= full cycle / crane cycle, which is exactly what
        the planning model reserves."""
        p, st = self.p, self.st
        b = st.berth(c.berth)
        d_imp = st.dist_berth_block(c.berth, c.yard)
        d_exp = st.dist_berth_block(c.berth, c.v.export_block) if c.v.export_block else d_imp
        rate = np.mean([q.rate_mph for q in st.qcs if q.zone == b.zone])
        qc_cyc = 60.0 / (rate * (1 - p.qc_interference * (c.cranes - 1))) * self.agg
        v = p.agv_speed_mps * 60.0
        fetch_d = d_imp / v + p.agv_handover_min
        fetch_l = 2 * d_exp / v + 60.0 / 22.0 * self.agg + p.agv_handover_min
        lvl = 1.0 if not self.enforce_agv_level else float(c.agv_level)
        return (max(1, int(math.ceil(lvl * (math.ceil(fetch_d / qc_cyc) + 1)))),
                max(1, int(math.ceil(lvl * (math.ceil(fetch_l / qc_cyc) + 1)))))

    def _next_move(self, c: _Call):
        A = self.agg
        nd = int(math.ceil(c.v.moves_discharge / A))
        nl = int(math.ceil(c.v.moves_load / A))
        if c.next_disc < nd:
            c.next_disc += 1
            return ("D", c.next_disc)
        if c.next_load < nl:
            c.next_load += 1
            return ("L", c.next_load)
        return None

    def _crane_slot(self, c: _Call, grant: Event, zone: str):
        env, p, A = self.env, self.p, self.agg
        q: _QC = yield grant
        if c.handled >= c.total:
            self.zone_store[zone].put(q)
            return
        berth = self.st.berth(c.berth)
        cx, cy = berth.x, 0.0
        c.active_cranes += 1
        pending: deque = deque()

        def request():
            mv = self._next_move(c)
            if mv is None:
                return
            ev = env.event()
            env.process(self._fetch(c, mv, cx, cy, ev))
            pending.append((mv, ev))

        L_disc, L_load = self._prefetch(c)
        nd = int(math.ceil(c.v.moves_discharge / A))

        def top_up():
            target = L_disc if c.next_disc < nd else L_load
            while len(pending) < target:
                before = len(pending)
                request()
                if len(pending) == before:
                    return

        top_up()
        rng = self.S.get("cycle", c.v.id)
        frng = self.S.get("qc_fail", q.id)
        while pending:
            mv, ev = pending.popleft()
            t0 = env.now
            agv = yield ev
            self.k["qc_idle_min"] += env.now - t0
            self.k["agv_crane_wait_min"] = self.k.get("agv_crane_wait_min", 0.0) + (env.now - agv.t_arrive) * A
            k_act = max(1, c.active_cranes)
            mean = 60.0 / (q.rate * (1 - p.qc_interference * (k_act - 1)))
            cyc = float(lognormal_from_mean_cv(rng, mean * A, 0.25))  # nominal rate includes handover
            h_new = q.age + cyc / 60.0
            if h_new >= q.ttf_age:  # breakdown during this move
                self.k["qc_failures"] += 1
                repair = float(lognormal_from_mean_cv(frng, q.mttr, 0.5))
                if self.logs is not None:
                    self.logs["qc_failures"].append({"t": env.now, "qc": q.id, "vessel": c.v.id,
                                                     "repair_min": round(repair, 1), "age_h": round(q.age, 1)})
                yield env.timeout(repair)
                q.age *= 0.5
                q.ttf_age = q.age + weibull_residual(frng, q.k, q.lam, q.age)
                h_new = q.age + cyc / 60.0
            self.k["risk"] += (h_new / q.lam) ** q.k - (q.age / q.lam) ** q.k
            yield env.timeout(cyc)
            if self.logs is not None:
                self.logs["crane_moves"].append({"t_start": env.now - cyc, "t_end": env.now, "vessel": c.v.id,
                                                 "berth": c.berth, "qc": q.id, "kind": mv[0], "cycle_min": round(cyc, 3),
                                                 "agv": agv.id})
            q.age = h_new
            q.op_h += cyc / 60.0
            self.k["qc_moves"] += A
            c.handled += 1
            env.process(self._deliver(c, mv, agv))
            if c.handled >= c.total and not c.done_ev.triggered:
                c.done_ev.succeed()
            top_up()
        c.active_cranes -= 1
        self.zone_store[zone].put(q)

    # ------------------------------------------------------------------------------------------
    def _travel(self, u: _AGV, tx: float, ty: float, loaded: bool, block: _Block | None = None):
        p = self.p
        d = abs(u.x - tx) + abs(u.y - ty)
        mult = 1.0
        if block is not None:
            block.heading += 1
            n = block.heading / max(1.0, p.lane_cap / self.agg)
            mult += p.lane_alpha * n * n
        noise = float(lognormal_from_mean_cv(self.S.get("agv", u.id), 1.0, 0.1))
        t = d / p.agv_speed_mps / 60.0 * mult * noise
        t_start = self.env.now
        yield self.env.timeout(t)
        if block is not None:
            block.heading -= 1
        if self.logs is not None:
            self.logs["agv_trips"].append({"t_start": t_start, "t_end": self.env.now, "agv": u.id,
                                           "from_x": u.x, "from_y": u.y, "to_x": tx, "to_y": ty,
                                           "km": round(d / 1000.0, 3), "loaded": loaded,
                                           "dest_block": block.id if block is not None else None,
                                           "battery_before": round(u.battery, 4)})
        km = d / 1000.0 * self.agg
        self.k["agv_loaded_km" if loaded else "agv_empty_km"] += km
        u.battery = max(0.0, u.battery - d / 1000.0 * p.agv_kwh_per_km / u.cap_kwh)
        u.x, u.y = tx, ty

    def _asc(self, b: _Block, teu_delta: float):
        p, env = self.p, self.env
        req = b.asc.request()
        yield req
        util = b.occ / b.cap
        mult = 1.0 + p.asc_cong_gain * max(0.0, (util - p.asc_cong_start) / (1 - p.asc_cong_start)) ** 2
        mult = min(mult, 10.0)
        svc = float(lognormal_from_mean_cv(self.S.get("asc", b.id), 60.0 / b.asc_mph * self.agg, 0.3)) * mult
        yield env.timeout(svc)
        b.asc.release()
        b.occ = min(b.cap, max(0.0, b.occ + teu_delta))
        self.k["rehandle"] += (mult - 1.0) * self.agg
        self.k["asc_moves"] += self.agg
        if env.now <= self.st.now + self.p.horizon_min:
            self.yard_peak = max(self.yard_peak, b.occ / b.cap)

    def _fetch(self, c: _Call, mv, cx, cy, ev: Event):
        p = self.p
        if mv[0] == "D":
            u = yield self.pool.get(nearest_chooser(cx, cy))
            u.t_busy = self.env.now
            yield from self._travel(u, cx, cy, loaded=False)
        else:
            eb = self.blocks[c.v.export_block or c.yard]
            u = yield self.pool.get(nearest_chooser(eb.x, eb.y))
            u.t_busy = self.env.now
            yield from self._travel(u, eb.x, eb.y, loaded=False, block=eb)
            yield from self._asc(eb, -p.teu_per_move * self.agg)
            yield from self._travel(u, cx, cy, loaded=True)
        u.t_arrive = self.env.now
        ev.succeed(u)

    def _deliver(self, c: _Call, mv, u: _AGV):
        p = self.p
        if mv[0] == "D":
            b = self.blocks[c.yard]
            yield from self._travel(u, b.x, b.y, loaded=True, block=b)
            yield from self._asc(b, p.teu_per_move * self.agg)
        self._release_agv(u)

    # ------------------------------------------------------------------------------------------
    def _low_demand(self) -> bool:
        if self.demand is None:
            return len(self.pool.items) * self.agg >= 0.3 * len(self.st.agvs)
        t0, dt, prof = self.demand
        i = int((self.env.now - t0) // dt)
        j = i + int(60 // dt)
        if i >= len(prof):
            return True
        window = prof[max(0, i):max(i + 1, j)]
        return float(window.max()) <= 0.70 * len(self.st.agvs)

    def _release_agv(self, u: _AGV):
        p = self.p
        self.k["agv_busy_min"] = self.k.get("agv_busy_min", 0.0) + (self.env.now - u.t_busy) * self.agg
        self.k["agv_jobs"] = self.k.get("agv_jobs", 0) + self.agg
        pol = self.charging_cfg.get("policy", "threshold")
        must = u.battery < p.battery_low
        opp = (pol == "lookahead" and u.battery < p.battery_opportunistic and self._low_demand()
               and self.charging_now < self.chargers.capacity)
        if must or opp:
            self.env.process(self._charge(u))
        else:
            self.pool.put(u)

    def _charge(self, u: _AGV):
        p, env = self.p, self.env
        yield from self._travel(u, self.depot[0], self.depot[1], loaded=False)
        req = self.chargers.request()
        yield req
        self.charging_now += 1
        self.k["charge_events"] += 1
        if env.now <= self.st.now + p.horizon_min:
            self.k["charge_peak"] = max(self.k["charge_peak"], self.charging_now)
        t = max(0.0, p.battery_target - u.battery) * u.cap_kwh / p.charge_kw * 60.0
        if self.logs is not None:
            self.logs["charging"].append({"t_start": env.now, "t_end": env.now + t, "agv": u.id,
                                          "soc_before": round(u.battery, 4), "soc_after": p.battery_target})
        yield env.timeout(t)
        self.k["charge_kwh"] = self.k.get("charge_kwh", 0.0) + max(0.0, p.battery_target - u.battery) * u.cap_kwh * self.agg
        u.battery = max(u.battery, p.battery_target)
        self.charging_now -= 1
        self.chargers.release()
        self.pool.put(u)

    def _sampler(self, every: float = 15.0):
        """Log yard occupancy and yard-crane queues for the whole run (replay / dashboards)."""
        env = self.env
        while True:
            for b in self.blocks.values():
                self.logs["yard_snapshots"].append({"t": env.now, "block": b.id, "occupancy_teu": round(b.occ, 1),
                                                    "util": round(b.occ / b.cap, 4), "asc_queue": b.asc.queue_len})
            if self.calls and all(c.depart is not None for c in self.calls.values()):
                return
            yield env.timeout(every)

    def _gate(self, b: _Block):
        rng = self.S.get("gate", b.id)
        env = self.env
        end = self.st.now + self.p.horizon_min
        while env.now < end:
            yield env.timeout(30.0)
            delta = b.bg * 0.5 + rng.normal(0, 6.0)
            b.occ = min(b.cap, max(0.0, b.occ + delta))
            self.yard_peak = max(self.yard_peak, b.occ / b.cap)

    # ------------------------------------------------------------------------------------------
    def run(self) -> dict[str, float]:
        env, p = self.env, self.p
        cap = self.st.now + p.sim_cap_min
        all_done = env.all_of([c.done_ev for c in self.calls.values()]) if self.calls else None
        while env._q and env.now < cap:
            if all_done is not None and all_done.processed and all(c.depart is not None for c in self.calls.values()):
                break
            if env.peek > cap:
                break
            env.step()
        return self._kpis(cap)

    def _kpis(self, cap: float) -> dict[str, float]:
        p, A = self.p, self.agg
        tard = tmax = wait = 0.0
        turn, late = [], 0
        last = self.st.now
        for c in self.calls.values():
            if c.depart is None:  # unfinished at cap: extrapolate remaining work at plan crane count
                rem = (c.total - c.handled) * A
                rate = max(1, c.cranes) * 27.0
                c.depart = cap + rem / rate * 60.0 + p.unmooring_min
                if c.berth_start is None:
                    c.berth_start = cap
            t = max(0.0, c.depart - c.v.etd)
            tard += c.v.priority * t
            tmax = max(tmax, t)
            late += t > 0
            if c.v.status != "berthed":
                wait += max(0.0, c.berth_start - c.arrival)
            turn.append((c.depart - c.arrival) / 60.0)
            last = max(last, c.depart)
        k = self.k
        energy_kwh = (k["agv_empty_km"] + k["agv_loaded_km"]) * p.agv_kwh_per_km + k["qc_moves"] * p.qc_kwh_per_move \
            + (k["asc_moves"] + k["rehandle"]) * p.asc_kwh_per_move
        return {
            "tardiness_wmin": tard,
            "tardiness_max_min": tmax,
            "vessels_late": float(late),
            "wait_min": wait,
            "turnaround_h": float(np.mean(turn)) if turn else 0.0,
            "makespan_h": (last - self.st.now) / 60.0,
            "qc_idle_h": k["qc_idle_min"] / 60.0,
            "agv_empty_km": k["agv_empty_km"],
            "yard_peak_util": self.yard_peak,
            "rehandles": k["rehandle"],
            "energy_mwh": energy_kwh / 1000.0,
            "charge_peak_kw": k["charge_peak"] * A * p.charge_kw,
            "qc_failures": float(k["qc_failures"]),
            "qc_failure_risk": k["risk"],
            "changes": float(self.plan.meta.get("n_changed", 0)),
            "agv_min_per_move": k.get("agv_busy_min", 0.0) / max(1, k.get("agv_jobs", 0)),
            # true cycle: busy time minus time queued under the crane as prefetch buffer
            "agv_cycle_min": (k.get("agv_busy_min", 0.0) - k.get("agv_crane_wait_min", 0.0)) / max(1, k.get("agv_jobs", 0)),
            "sim_events": float(self.env.n_events),
        }


def simulate(st: TerminalState, plan: Plan, seed: int, agg: int = 1) -> dict[str, float]:
    return PortSim(st, plan, seed, agg=agg).run()
