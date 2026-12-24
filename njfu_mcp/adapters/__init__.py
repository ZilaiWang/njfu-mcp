"""南京林业大学各校园子系统适配器。"""

from .art import ArtAdapter
from .badminton import BadmintonAdapter
from .base import CampusAdapter
from .bus import BusAdapter
from .chaoxing import ChaoxingAdapter
from .ehall import EhallAdapter
from .icard import IcardAdapter
from .jwxt import JwxtAdapter
from .library import LibraryAdapter
from .libseat import LibseatAdapter
from .pay import PayAdapter
from .pingjia import PingjiaAdapter
from .repair import RepairAdapter
from .sjjx import SjjxAdapter
from .sjyr import SjyrAdapter
from .sports import SportsAdapter
from .teacher import TeacherAdapter
from .zhxg import ZhxgAdapter
from .zzdy import ZzdyAdapter

__all__ = [
    "CampusAdapter",
    "JwxtAdapter",
    "EhallAdapter",
    "ZhxgAdapter",
    "LibraryAdapter",
    "LibseatAdapter",
    "IcardAdapter",
    "BadmintonAdapter",
    "SportsAdapter",
    "BusAdapter",
    "RepairAdapter",
    "SjyrAdapter",
    "TeacherAdapter",
    "ChaoxingAdapter",
    "ZzdyAdapter",
    "PayAdapter",
    "PingjiaAdapter",
    "SjjxAdapter",
    "ArtAdapter",
]
