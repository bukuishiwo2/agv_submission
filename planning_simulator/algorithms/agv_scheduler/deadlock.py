from collections import defaultdict
from typing import Dict, Iterable, List, Optional, Set


class DeadlockDetector:
    def __init__(self, wait_threshold: float = 20.0):
        self.wait_threshold = wait_threshold
        self.waiting_since: Dict[str, float] = {}

    def reset(self) -> None:
        self.waiting_since.clear()

    def mark_waiting(self, agv_id: str, now: float) -> None:
        self.waiting_since.setdefault(agv_id, now)

    def mark_moving(self, agv_id: str) -> None:
        self.waiting_since.pop(agv_id, None)

    def stale_waiters(self, now: float) -> List[str]:
        return [agv_id for agv_id, ts in self.waiting_since.items() if now - ts >= self.wait_threshold]

    def find_cycle(self, waits_for: Dict[str, str]) -> List[str]:
        visited: Set[str] = set()
        active: Set[str] = set()

        def dfs(node: str, stack: List[str]) -> Optional[List[str]]:
            visited.add(node)
            active.add(node)
            nxt = waits_for.get(node)
            if nxt:
                if nxt not in visited:
                    found = dfs(nxt, stack + [nxt])
                    if found:
                        return found
                elif nxt in active:
                    idx = stack.index(nxt) if nxt in stack else 0
                    return stack[idx:]
            active.discard(node)
            return None

        for node in waits_for:
            if node not in visited:
                found = dfs(node, [node])
                if found:
                    return found
        return []
