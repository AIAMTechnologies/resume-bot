from __future__ import annotations

from .agencies import GTT, Bevertec, Hays, Procom, Raise, Randstad, RobertHalf, SISystems
from .ats_boards import Ashby, Greenhouse, Lever
from .base import Source
from .extra_boards import JazzHR, Recruitee, SmartRecruiters, Workable
from .indeed import Indeed
from .linkedin import LinkedIn
from .workday import External, Workday

SOURCES: dict[str, Source] = {s.name: s for s in [Greenhouse(), Lever(), Ashby(),
                                                   SmartRecruiters(), JazzHR(), Workable(), Recruitee(),
                                                   LinkedIn(), Indeed(), Workday(), External(),
                                                   GTT(), Raise(), Randstad(), Hays(), RobertHalf(), Procom(),
                                                   SISystems(), Bevertec()]}


def get(name: str) -> Source:
    return SOURCES[name]
