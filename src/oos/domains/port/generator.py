"""Synthetic terminals and scenarios (seeded, reproducible).

All numbers are *plausible but made up*. They are loosely shaped by public facts (berth lengths ~400 m
for mega-vessels, ~25-30 QC moves/h, AGV terminals), never presented as PSA data.
"""

from __future__ import annotations

import numpy as np
from pydantic import BaseModel

from .model import AGV, QC, Berth, TerminalParams, TerminalState, Vessel, YardBlock


class TerminalConfig(BaseModel):
    n_zones: int = 3
    berths_per_zone: int = 2
    qcs_per_zone: int = 8
    berth_length_m: float = 440.0
    berth_depths_m: tuple[float, ...] = (18.0, 16.0)  # cycled per berth within a zone
    n_blocks: int = 8
    block_capacity_teu: float = 9000.0
    asc_per_block: int = 6  # each 'block' is a yard zone of several stacks
    n_agvs: int = 100
    n_chargers: int = 8


class ScenarioConfig(BaseModel):
    horizon_h: float = 24.0
    n_vessels: int = 11
    n_berthed: int = 2
    yard_util_range: tuple[float, float] = (0.55, 0.78)
    battery_range: tuple[float, float] = (0.30, 0.95)
    eta_sd_min: tuple[float, float] = (15.0, 60.0)
    etd_buffer_h: float = 4.0
    std_cranes: int = 4
    classes: list[str] | None = None  # force the vessel class sequence (else random by class weight)


VESSEL_CLASSES = {
    #          length draft  moves range   max_qc  weight
    "feeder": (180.0, 10.5, (300, 800), 3, 0.35),
    "medium": (300.0, 13.5, (1000, 1800), 5, 0.45),
    "mega": (399.0, 16.0, (2000, 3000), 6, 0.20),
}
SERVICES = ["AE1", "AE7", "TP3", "ME2", "SEA5", "IND1", "OCX"]
NAMES = ["Alpha", "Bravo", "Cosco Star", "Delta", "Echo Bay", "Fortune", "Golden Gate", "Horizon", "Iris",
         "Jade", "Kestrel", "Lumen", "Meridian", "Nova", "Orion", "Pacific", "Quartz", "Raven", "Sirius",
         "Tethys", "Ursa", "Vega", "Wren", "Xanthe", "Yuki", "Zephyr"]


def make_terminal(cfg: TerminalConfig, rng: np.random.Generator) -> tuple[list[Berth], list[QC], list[YardBlock],
                                                                          list[AGV], tuple[float, float]]:
    berths, qcs = [], []
    bi = 0
    for z in range(cfg.n_zones):
        zid = f"Z{z + 1}"
        for j in range(cfg.berths_per_zone):
            bi += 1
            berths.append(Berth(f"B{bi}", zid, x=(bi - 0.5) * cfg.berth_length_m, length_m=cfg.berth_length_m,
                                depth_m=cfg.berth_depths_m[j % len(cfg.berth_depths_m)]))
        for _ in range(cfg.qcs_per_zone):
            qid = f"QC{len(qcs) + 1:02d}"
            scale = float(rng.uniform(500, 800))
            qcs.append(QC(qid, zid, rate_mph=float(rng.normal(28, 1.5)), weibull_scale_h=scale,
                          age_h=float(rng.uniform(0.05, 0.6) * scale)))
    quay_len = bi * cfg.berth_length_m
    blocks = []
    per_row = int(np.ceil(cfg.n_blocks / 2))
    for i in range(cfg.n_blocks):
        row, col = divmod(i, per_row)
        blocks.append(YardBlock(f"Y{chr(65 + i)}", x=(col + 0.5) * quay_len / per_row, y=150.0 + 250.0 * row,
                                capacity_teu=cfg.block_capacity_teu, occupancy_teu=0.0, n_asc=cfg.asc_per_block))
    depot = (quay_len / 2, 650.0)
    agvs = [AGV(f"AGV{i + 1:03d}", battery=0.8, x=depot[0], y=depot[1]) for i in range(cfg.n_agvs)]
    return berths, qcs, blocks, agvs, depot


def _vessel(rng, vid, name, cls, eta, sd, cfg: ScenarioConfig, p: TerminalParams, blocks) -> Vessel:
    L, D, (mlo, mhi), mq, _ = VESSEL_CLASSES[cls]
    moves = int(rng.integers(mlo, mhi))
    disc = int(moves * rng.uniform(0.45, 0.6))
    std_rate = cfg.std_cranes * 27.0 * (1 - p.qc_interference * (cfg.std_cranes - 1))
    std_dur = moves / std_rate * 60 + p.mooring_min + p.unmooring_min
    return Vessel(
        id=vid, name=f"MV {name}", service=str(rng.choice(SERVICES)), length_m=L, draft_m=D,
        moves_discharge=disc, moves_load=moves - disc, eta=float(eta), eta_sd_min=float(sd),
        etd=float(eta + std_dur + cfg.etd_buffer_h * 60), priority=int(rng.choice([1, 2, 3], p=[0.5, 0.35, 0.15])),
        max_qc=mq, export_block=str(rng.choice([b.id for b in blocks])),
    )


def make_scenario(seed: int = 0, tcfg: TerminalConfig | None = None, scfg: ScenarioConfig | None = None,
                  clock0: str = "06:00") -> TerminalState:
    tcfg, scfg = tcfg or TerminalConfig(), scfg or ScenarioConfig()
    rng = np.random.default_rng(seed)
    p = TerminalParams(horizon_min=scfg.horizon_h * 60)
    berths, qcs, blocks, agvs, depot = make_terminal(tcfg, rng)
    for b in blocks:
        b.occupancy_teu = float(rng.uniform(*scfg.yard_util_range) * b.capacity_teu)
        b.bg_teu_per_h = float(rng.normal(-30, 10))  # trucks collect imports: net outflow
    for a in agvs:
        a.battery = float(rng.uniform(*scfg.battery_range))
        blk = blocks[int(rng.integers(len(blocks)))]
        a.x, a.y = blk.x, blk.y
    classes = list(VESSEL_CLASSES)
    w = np.array([VESSEL_CLASSES[c][4] for c in classes])
    vessels = []
    names = list(NAMES)
    rng.shuffle(names)
    etas = np.sort(rng.uniform(0, scfg.horizon_h * 60 * 0.85, scfg.n_vessels))
    for i, eta in enumerate(etas):
        cls = scfg.classes[i % len(scfg.classes)] if scfg.classes else str(rng.choice(classes, p=w / w.sum()))
        vessels.append(_vessel(rng, f"V{i + 1:02d}", names[i % len(names)], cls, eta,
                               rng.uniform(*scfg.eta_sd_min), scfg, p, blocks))
    st = TerminalState(clock0, 0.0, berths, qcs, blocks, agvs, vessels, tcfg.n_chargers, depot, p,
                       name=f"random-{seed}")
    # some vessels already alongside at t=0 (in progress, frozen for planning)
    for k in range(min(scfg.n_berthed, len(berths))):
        cls = ["mega", "medium"][k % 2]
        v = _vessel(rng, f"V{len(vessels) + 1:02d}", names[(len(vessels)) % len(names)], cls,
                    -float(rng.uniform(120, 600)), 0.0, scfg, p, blocks)
        b = next(b for b in berths[k * 2 % len(berths):] + berths if st.compatible(v, b) and
                 not any(x.berth == b.id for x in vessels))
        v.status, v.berth, v.cranes_now = "berthed", b.id, min(v.max_qc, scfg.std_cranes)
        v.yard_now = min(blocks, key=lambda y: abs(y.x - b.x) + y.y).id
        v.moves_done = int(v.moves * rng.uniform(0.2, 0.6))
        v.arrived_at, v.berthed_at = v.eta, v.eta + 15
        vessels.append(v)
    return st


def deck_scenario(seed: int = 7) -> TerminalState:
    """The deck's 11:40 story, made concrete and computable.

    Before the disruption (state at 11:40 with announced ETAs):
      * Vessel A (mega, priority 3) announced for 12:40, Vessel B (medium) for 13:10, same zone.
      * QC07 is heavily used, yard block YC sits at ~82%, and 18 AGVs are below 30% battery.
    The disruption events (see ``disruptions.deck_events``) then delay A by 52 min, raise QC07's hazard,
    add a yard surge into YC and confirm the battery situation.
    """
    mix = ["feeder", "medium", "feeder", "medium", "mega", "feeder", "medium", "medium", "feeder"]
    st = make_scenario(seed, scfg=ScenarioConfig(n_vessels=9, n_berthed=2, classes=mix), clock0="11:40")
    p = st.params
    blocks = st.blocks
    rng = np.random.default_rng(seed + 1000)
    a = _vessel(rng, "VA", "Alpha", "mega", 60.0, 25.0, ScenarioConfig(), p, blocks)
    a.priority, a.max_qc, a.export_block = 3, 6, "YD"
    b = _vessel(rng, "VB", "Bravo", "medium", 90.0, 20.0, ScenarioConfig(), p, blocks)
    b.priority, b.export_block = 2, "YC"
    st.vessels = [a, b] + [v for v in st.vessels if v.eta > 150 or v.status == "berthed"]
    yc = st.block("YC")
    yc.occupancy_teu = 0.82 * yc.capacity_teu
    yc.bg_teu_per_h = 25.0
    for ag in st.agvs[:18]:
        ag.battery = float(rng.uniform(0.21, 0.29))
    qc7 = st.qc("QC07")
    qc7.age_h = 0.75 * qc7.weibull_scale_h
    st.name = "deck-11:40"
    return st
