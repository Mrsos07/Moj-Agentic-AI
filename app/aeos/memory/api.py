"""MemoryAPI — the single internal entry point over every memory system.

| system | backing | used for |
|---|---|---|
| long-term (``agent_memory``) | ``agent_memories`` + Qdrant | owner preferences, instructions, facts, lessons, events |
| cycle layers (``MemoryManager``) | ``employee_memories`` + Qdrant (semantic/long_term) | working/conversation/long_term/semantic/reflection |
| conversations (``MemoryService``) | ``conversations``/``messages`` + rolling summary | chat history and short-term context |
| graph (Graphiti) | Neo4j, tracked ingest in ``graph_ingest`` | temporal facts per employee |

Every call goes through the same security gateway as the underlying modules (scopes are authorized against
the bound principal), and ``recall`` fuses all origins with Reciprocal Rank Fusion while keeping each item
tagged with its own scope and origin, so results of different agents are never merged into one identity.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Sequence

from . import agent_memory as AM
from .base import MemoryLayerType
from .retrieval import RRF_K

logger = logging.getLogger("aeos.memory.api")


class MemoryAPI:
    def __init__(self, manager=None, graph=None) -> None:
        self._manager = manager
        self._graph = graph

    # ── wiring ──
    @property
    def manager(self):
        if self._manager is None:
            try:
                from ..bootstrap import get_platform

                self._manager = get_platform().container.resolve("memory")
            except Exception:  # noqa: BLE001
                from .manager import MemoryManager

                self._manager = MemoryManager()
        return self._manager

    @property
    def graph(self):
        if self._graph is None:
            from .graphiti_store import get_graphiti_store

            self._graph = get_graphiti_store()
        return self._graph

    # ── writes ──
    def remember(self, scope: str, content: str, *, kind: str = "fact", importance: int = 2,
                 source: Optional[str] = None, key: Optional[str] = None,
                 meta: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        return AM.add(scope, content, kind, importance, key=key, meta=meta, source=source)

    def remember_layer(self, employee_id: str, layer: MemoryLayerType, content: str, *, source: str = "agent",
                       importance: int = 1, key: Optional[str] = None, metadata: Optional[Dict] = None) -> None:
        self.manager.remember(employee_id, layer, content, key=key, importance=importance,
                              metadata=metadata, source=source)

    def forget(self, memory_id: int, scopes: Sequence[str]) -> bool:
        return AM.delete(memory_id, scopes)

    def set_status(self, memory_id: int, scopes: Sequence[str], status: str, reason: str = "") -> bool:
        return AM.set_status(memory_id, scopes, status, reason)

    def ingest_episode(self, employee_id: str, payload, *, name: str = "episode",
                       source_description: str = "aeos memory api") -> int:
        from . import graph_ingest

        return graph_ingest.submit(employee_id, payload, name=name, source_description=source_description)

    def ingest_status(self, ingest_id: int) -> Optional[Dict[str, Any]]:
        from . import graph_ingest

        return graph_ingest.status(ingest_id)

    # ── conversations ──
    def conversation_context(self, db, conversation_id: int, **kw) -> Dict[str, Any]:
        return AM.chat_context(db, conversation_id, **kw)

    def conversation_history(self, db, conversation_id: int, limit: int = 20):
        from app.services.memory_service import memory_service

        return memory_service.get_conversation_history(db, conversation_id, limit)

    # ── reads ──
    def recall(self, scopes: Sequence[str], query: str, k: int = 6, *, kinds: Sequence[str] = AM.LONG_KINDS + ("event",),
               include_layers: bool = False, include_graph: bool = False, min_relevance: float = 0.15,
               max_graph_agents: int = 3) -> List[Dict[str, Any]]:
        """Graph-aware hybrid recall. Items: ``{origin, scope, content, trust_level, score, id?}``."""
        lists: Dict[str, List[Dict[str, Any]]] = {
            "memory": [{**m, "origin": "memory"} for m in AM.search(scopes, query, k * 2, kinds=kinds,
                                                                     min_relevance=min_relevance)]}
        employees = [s.split(":", 1)[1] for s in scopes if s.startswith("employee:")]
        if include_layers:
            layer_items = []
            for eid in employees:
                for layer in (MemoryLayerType.SEMANTIC, MemoryLayerType.LONG_TERM):
                    for r in self.manager.recall(eid, layer, query=query, limit=k):
                        layer_items.append({"origin": "layer", "layer": layer.value, "scope": f"employee:{eid}",
                                            "content": r.content, "trust_level": r.trust_level,
                                            "importance": r.importance})
            lists["layer"] = layer_items
        if include_graph and employees:
            graph_items = []
            graph = self.graph
            try:
                ready = graph is not None and getattr(graph, "available", False)
            except Exception:  # noqa: BLE001
                ready = False
            if ready:
                for eid in employees[:max_graph_agents]:
                    try:
                        facts = graph.search_facts(eid, [query], limit=k, include_recent=False) or []
                    except Exception:  # noqa: BLE001 - the graph is optional; SQL results still answer
                        logger.debug("graph recall failed for %s", eid, exc_info=True)
                        continue
                    graph_items += [{"origin": "graph", "scope": f"employee:{eid}", "content": f,
                                     "trust_level": "derived", "kind": "fact"} for f in facts]
            lists["graph"] = graph_items
        return self._fuse(lists, k)

    @staticmethod
    def _fuse(lists: Dict[str, List[Dict[str, Any]]], k: int) -> List[Dict[str, Any]]:
        from .context_builder import _duplicate, _words

        scored: Dict[int, float] = {}
        items: List[Dict[str, Any]] = []
        for origin_items in lists.values():
            for rank, item in enumerate(origin_items):
                items.append(item)
                scored[id(item)] = 1.0 / (RRF_K + rank + 1) + (0.002 if item.get("trust_level") == "owner" else 0.0)
        seen, out = [], []
        for item in sorted(items, key=lambda x: scored[id(x)], reverse=True):
            words = _words(item.get("content", ""))
            if _duplicate(words, seen, 0.85):
                continue
            seen.append(words)
            out.append({**item, "score": round(scored[id(item)], 5)})
            if len(out) >= k:
                break
        return out

    def build_context(self, sections, header: str = "", total_budget: Optional[int] = None):
        from .context_builder import build

        return build(sections, header=header, total_budget=total_budget)

    def status(self) -> Dict[str, Any]:
        from . import graph_ingest, indexer, retrieval
        from .vector_store import store

        return {"index": {"health": store().health(), "outbox": indexer.outbox_counts(), **retrieval.describe()},
                "graph_ingest": graph_ingest.counts()}


memory_api = MemoryAPI()
