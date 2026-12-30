"""teardown.py — topological cleanup (children→parents) + ALL-ROWS leak verification."""
from __future__ import annotations

from .object_registry import load_registry


def topo_order(registry: dict | None = None) -> list[str]:
    """Return delete order: every object before its parent (per parent_join_field).

    Kahn-style topological sort on the parent_join_field edges. The loop places
    parents before children (top-down); we reverse at the end so children are
    deleted before the object they point at (FK-safe).
    """
    reg = registry or load_registry()
    # edge: child -> parent (child must be deleted first)
    parents = {api: e.parent_join_field for api, e in reg.items()
               if e.parent_join_field in reg}
    order, placed = [], set()
    remaining = set(reg.keys())
    while remaining:
        progressed = False
        for api in sorted(remaining):
            par = parents.get(api)
            if par is None or par in placed or par not in remaining:
                order.append(api); placed.add(api); remaining.discard(api); progressed = True
        if not progressed:  # cycle guard — append the rest deterministically
            order.extend(sorted(remaining)); break
    # parents were placed first => reverse so children come first (FK-safe delete)
    return list(reversed(order))


def carrier_scope(registry):
    """Return the name checks and their limits for a client registry."""
    carriers = [api for api, entry in registry.items() if entry.test_record_carrier]
    children = [api for api in carriers if registry[api].parent_join_field]
    gap = ("A name prefix cannot verify child records linked through a parent. Check cleanup for "
           + ", ".join(children) + ".") if children else ""
    return carriers, gap


class MissingCount(ValueError):
    """Other objects may still have observed survivors."""

    def __init__(self, objects, survivors, *, query_failed=False):
        self.query_failed = query_failed
        super().__init__("No valid cleanup count for " + ", ".join(objects) + ".")
        self.survivors = survivors


def verify_zero_leak(sf, runid: str, objects: list[str]) -> dict[str, int]:
    """Count TEST-<runid> survivors WITH ALL ROWS (sees recycle bin). Returns {obj: count>0}.

    # [LIVE] note: prefix-based scoping (`Name LIKE '<runid>-%'`) catches provisioned
    # PARENTS; non-Name-prefixed carrier CHILDREN (Hours/Benefits/etc., created by
    # managed controllers) are scoped by `Test_Record__c=true` + parent join in the
    # live phase — track for live cert.
    """
    leaks = {}
    missing = []
    query_failed = False
    for obj in objects:
        try:
            rows = sf.query(
                f"SELECT COUNT(Id) c FROM {obj} WHERE Name LIKE '{runid}-%'", all_rows=True,
            )
        except Exception:
            query_failed = True
            missing.append(obj)
            continue
        row = rows[0] if isinstance(rows, list) and len(rows) == 1 else None
        count = row.get("c") if isinstance(row, dict) else None
        if type(count) is not int or count < 0:
            missing.append(obj)
        elif count:
            leaks[obj] = count
    if missing:
        raise MissingCount(missing, leaks, query_failed=query_failed)
    return leaks
