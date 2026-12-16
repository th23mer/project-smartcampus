"""Liste autorisée des outils de consultation, sans écriture."""

from types import MappingProxyType

from app.tools.catalogue_tools import check_eligibility, get_admission_conditions, get_fees
from app.tools.search_catalogue import explore_paths_from, search_catalogue

TOOLS = MappingProxyType(
    {
        fn.__name__: fn
        for fn in (
            search_catalogue,
            explore_paths_from,
            get_admission_conditions,
            get_fees,
            check_eligibility,
        )
    }
)
