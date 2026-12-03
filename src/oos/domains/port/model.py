"""Container-terminal state model (PortSync domain pack).

Scope (v1, matches the plan): vessels, berths grouped into quay zones, quay cranes (QCs) pooled per
zone, an AGV fleet with batteries, yard blocks with yard cranes (ASCs), and a charger depot. Trucks and
weather enter only as signals (yard background flow, ETA uncertainty).

Geometry is a simple 2D layout in metres: quay along the x axis (y=0), yard blocks behind it, and the
charger depot further back. AGV distances are Manhattan distances, which is close to how AGVs drive.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Literal

from ...kernel.rng import weibull_hazard, weibull_prob_fail


@dataclass
class Berth:
    id: str
    zone: str
    x: float  # quay position (m) of berth centre
    length_m: float
    depth_m: float


@dataclass
class QC:
    id: str
    zone: str
    rate_mph: float = 28.0  # nominal moves per hour
    weibull_k: float = 1.8
    weibull_scale_h: float = 600.0  # characteristic life in operating hours
    age_h: float = 0.0  # operating hours since last renewal
    down_until: float | None = None  # unavailable (repair/maintenance) until t (min)
    mttr_min: float = 90.0
    inspection_min: float = 120.0  # duration if pulled for preventive inspection

    def hazard_per_h(self) -> float:
        return weibull_hazard(self.weibull_k, self.weibull_scale_h, self.age_h)

    def p_fail(self, hours: float) -> float:
        return weibull_prob_fail(self.weibull_k, self.weibull_scale_h, self.age_h, hours)


@dataclass
class YardBlock:
    id: str
    x: float
    y: float
    capacity_teu: float
    occupancy_teu: float
    n_asc: int = 2
    asc_mph: float = 22.0  # moves per hour per ASC at low occupancy
    bg_teu_per_h: float = 0.0  # net gate flow (trucks in - out), external signal

    @property
    def util(self) -> float:
        return self.occupancy_teu / self.capacity_teu


@dataclass
class AGV:
    id: str
    battery: float  # state of charge, 0..1
    x: float
    y: float
    capacity_kwh: float = 150.0


@dataclass
class Vessel:
    id: str
    name: str
    service: str
    length_m: float
    draft_m: float
    moves_discharge: int
    moves_load: int
    eta: float  # announced ETA (min, relative to state clock)
    eta_sd_min: float  # forecast uncertainty (std of arrival error)
    etd: float  # committed departure (end of berth window)
    priority: int = 1  # 1..3, weight on lateness
    max_qc: int = 5
    export_block: str = ""
    status: Literal["expected", "berthed", "done"] = "expected"
    berth: str | None = None  # if berthed
    cranes_now: int = 0  # if berthed
    yard_now: str | None = None  # if berthed
    moves_done: int = 0  # if berthed
    arrived_at: float | None = None
    berthed_at: float | None = None

    @property
    def moves(self) -> int:
        return self.moves_discharge + self.moves_load

    @property
    def moves_remaining(self) -> int:
        return self.moves - self.moves_done


@dataclass
class TerminalParams:
    agv_speed_mps: float = 4.5
    agv_kwh_per_km: float = 1.1
    agv_handover_min: float = 0.4  # QC <-> AGV transfer
    charge_kw: float = 150.0
    battery_low: float = 0.20  # threshold policy
    battery_target: float = 0.90
    battery_opportunistic: float = 0.55  # lookahead policy
    qc_interference: float = 0.05  # productivity loss per extra crane on a vessel
    qc_kwh_per_move: float = 6.0
    asc_kwh_per_move: float = 4.0
    asc_cong_start: float = 0.80  # yard utilisation where rehandling starts to bite
    asc_cong_gain: float = 4.0
    lane_cap: int = 10  # AGVs heading to the same block before congestion
    lane_alpha: float = 0.6
    teu_per_move: float = 1.6
    mooring_min: float = 30.0
    unmooring_min: float = 20.0
    berth_gap_min: float = 30.0  # clearance between consecutive calls at a berth
    berth_clearance_m: float = 30.0
    ukc_m: float = 1.0  # under-keel clearance
    yard_max_util: float = 0.95
    min_qc: int = 2
    horizon_min: float = 24 * 60
    sim_cap_min: float = 4 * 24 * 60  # run sim at most this long
    dt_min: int = 5  # planning-model time grid
    charging_reserve_frac: float = 0.10
    qc_lookahead: int = 2  # AGVs requested ahead per crane
    # planner calibration against the twin (see PortDomain.calibrate): real AGV cycles run longer than
    # free-flow travel because of lane congestion, yard-crane queues and charging detours
    plan_agv_cycle_factor: float = 1.0


@dataclass
class TerminalState:
    clock0: str  # wall-clock label of t=0, e.g. "11:40"
    now: float
    berths: list[Berth]
    qcs: list[QC]
    blocks: list[YardBlock]
    agvs: list[AGV]
    vessels: list[Vessel]
    n_chargers: int
    depot: tuple[float, float]
    params: TerminalParams = field(default_factory=TerminalParams)
    name: str = "terminal"

    # ---- lookups -------------------------------------------------------------------------------
    def berth(self, bid: str) -> Berth:
        return next(b for b in self.berths if b.id == bid)

    def block(self, yid: str) -> YardBlock:
        return next(b for b in self.blocks if b.id == yid)

    def vessel(self, vid: str) -> Vessel:
        return next(v for v in self.vessels if v.id == vid)

    def qc(self, qid: str) -> QC:
        return next(q for q in self.qcs if q.id == qid)

    @property
    def zones(self) -> list[str]:
        return sorted({b.zone for b in self.berths})

    def zone_qcs(self, zone: str) -> list[QC]:
        return [q for q in self.qcs if q.zone == zone]

    def active_vessels(self) -> list[Vessel]:
        return [v for v in self.vessels if v.status != "done"]

    def dist_berth_block(self, bid: str, yid: str) -> float:
        b, y = self.berth(bid), self.block(yid)
        return abs(b.x - y.x) + y.y

    def compatible(self, v: Vessel, b: Berth) -> bool:
        p = self.params
        return v.length_m + p.berth_clearance_m <= b.length_m and v.draft_m + p.ukc_m <= b.depth_m

    def clone(self) -> TerminalState:
        return copy.deepcopy(self)

    def clock(self, t: float) -> str:
        h0, m0 = (int(x) for x in self.clock0.split(":"))
        tot = h0 * 60 + m0 + int(round(t))
        day, rem = divmod(tot, 24 * 60)
        s = f"{rem // 60:02d}:{rem % 60:02d}"
        return s if day == 0 else f"{s}+{day}d"
