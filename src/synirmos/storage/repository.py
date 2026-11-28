"""Repository vocabulary and compatibility index/count defaults, not persistence."""

PARENT_COMMIT = "PARENT_COMMIT"
MEMBER_OF = "MEMBER_OF"
OF_FILE = "OF_FILE"
HAS_LABEL = "HAS_LABEL"
CHILD_OF = "CHILD_OF"
TIP_OF = "TIP_OF"
MERGED_AS = "MERGED_AS"

NODE_INDEXES = ("sha", "path", "number", "name", "prov_run_id")
EDGE_INDEXES = ("run_id",)
NODE_LABELS = ("Commit", "File", "Snapshot", "WorkItem", "ProviderLabel", "Branch")
EDGE_TYPES = (PARENT_COMMIT, MEMBER_OF, OF_FILE, HAS_LABEL, CHILD_OF, TIP_OF, MERGED_AS)
