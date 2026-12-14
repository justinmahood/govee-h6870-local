"""Application bridges, including optional Home Assistant speech support."""

from .._workspace import extend_package as _extend_package

_extend_package(__path__, __name__, __file__)
del _extend_package

from ._api import *
from ._api import __all__ as __all__
