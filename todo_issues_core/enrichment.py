#!/usr/bin/env python3
"""
Automatic feature classification and conservative hard-dependency linking
for newly created or ingested Todo Issues.

Runs automatically on `IssueRepository.create_issue()` (and therefore `ingest_issue`
and `ingest_batch`) so new issues are immediately connected to their domain feature
and related open prerequisites without manual backfills.
"""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from . import models

ISS_ID_RE = re.compile(r"\b(ISS-\d+)\b", re.IGNORECASE)
DEPENDS_LINE_RE = re.compile(
    r"(?:depends\s+on|blocked\s+by)\s*(?:\*\*|__)?\s*[:/]",
    re.IGNORECASE,
)
PRODUCER_TITLE_RE = re.compile(
    r"\b(add|create|introduce|implement|consolidate|unify|deepen|migrate|enforce|extract|build|broadcast|stream|isolate|replace)\b",
    re.IGNORECASE,
)
CONSUMER_TITLE_RE = re.compile(
    r"\b(document|reconcile|harden|adopt|wire|integrate|extend|complete|test|verify|update\s+docs?|align|cleanup|remove\s+legacy|replace\s+.*polling)\b",
    re.IGNORECASE,
)
TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9_-]{2,}", re.IGNORECASE)
STOP_TOKENS = {
    "the", "and", "for", "with", "from", "into", "that", "this", "when", "only",
    "use", "using", "via", "add", "fix", "update", "make", "ensure", "issue",
    "code", "file", "files", "test", "tests", "docs", "src", "app", "lib",
}

# Repo-aware domain classifiers (checked after peer-issue matching, before path fallback)
_DOMAIN_RULES: List[Tuple[str, re.Pattern[str]]] = [
    ("sanctuary-and-initiation", re.compile(r"sanctuary|initiation\s*quest|sealed\s*threshold|awakening|onboarding\s*guard|codex|vespera://", re.I)),
    ("story-cards-and-sharing", re.compile(r"story\s*card|story\s*sequence|carousel|share|export|grimoire|pinning", re.I)),
    ("billing-and-offerings", re.compile(r"offering|altar|billing|revenuecat|admob|reward|vigil|ledger|token|credit|purchase|iap|pack\s*catalog|restore_purchases|402", re.I)),
    ("camera-and-proxy-deck", re.compile(r"camera|proxy\s*deck|card\s*roster|vision|scan", re.I)),
    ("narrative-graph-and-dialogue", re.compile(r"narrative|causal\s*engine|dialogue|goal\s*accountability|journal|memory|arcana\s*thread", re.I)),
    ("profile-and-natal-chart", re.compile(r"natal|profile|zodiac|astrology|birth|elemental\s*discipline", re.I)),
    ("hub-websocket-and-telemetry", re.compile(r"ws/hub-status|ws/telemetry|websocket|telemetry|hubstatusstore|plugin\s*factory", re.I)),
    ("active-project-and-ipc", re.compile(r"active_project|set_project|uds|ipc\.sock|socket\s*transport|adr\s*0016", re.I)),
    ("agentapi-and-sdk", re.compile(r"agentapi|llmproxy|conversation_manager|gravitron[_-]sdk|cwd\s*isolation", re.I)),
    ("todo-issues-workflow", re.compile(r"todo[-_]issues|auto[-_]queue|worktree|validity|cartographer|code[-_]improve", re.I)),
    ("security-and-encryption", re.compile(r"encrypt|mmkv|keychain|keystore|auth|jwt|oauth|security|fail[- ]?closed|native[- ]?binary", re.I)),
    ("design-system-and-ui", re.compile(r"quietmark|single\s*heavy\s*stone|single[- ]gold|design[- ]?system|theme|typography|animation|haptic|audio|modal|topbar|a11y", re.I)),
    ("reading-flow-and-sse", re.compile(r"sse|stream|scanner|assembler|divination|oracle|reading|spread|follow[- ]?up|xhr|fetch", re.I)),
    ("backend-infra-and-docs", re.compile(r"railway|lifespan|sqlalchemy|database|migration|pytest|conftest|schema|pydantic|api/config|package\s*bootstrap|documentation|reconcile\s+docs", re.I)),
]


def is_ignored_shared_file(path_str: str) -> bool:
    """Returns True for generic docs/configs/test files that should not induce hard dependencies."""
    norm = path_str.strip().lower().replace("\\", "/")
    if not norm:
        return True
    if norm.endswith((".md", ".mdx", ".rst", ".txt", ".json", ".lock", ".yaml", ".yml", ".toml")):
        return True
    name = Path(norm).name
    if ".test." in name or ".spec." in name or name.startswith("test_") or name == "conftest.py":
        return True
    if "/tests/" in f"/{norm}" or norm.startswith("tests/"):
        return True
    return False


def _norm_prod_files(files: Sequence[str]) -> set[str]:
    out: set[str] = set()
    for f in files or []:
        norm = f.strip().lower().replace("\\", "/").lstrip("./")
        if norm and not is_ignored_shared_file(norm):
            out.add(norm)
    return out


def _tokens(text: str) -> set[str]:
    return {
        t.lower()
        for t in TOKEN_RE.findall(text or "")
        if t.lower() not in STOP_TOKENS
    }


def _foundational_score(issue: models.Issue) -> int:
    score = 0
    if PRODUCER_TITLE_RE.search(issue.title or ""):
        score += 2
    if CONSUMER_TITLE_RE.search(issue.title or ""):
        score -= 2
    if issue.status == models.IssueStatus.READY:
        score += 1
    if issue.priority in (models.IssuePriority.CRITICAL, models.IssuePriority.HIGH):
        score += 1
    labels = {lbl.lower() for lbl in (issue.labels or [])}
    if labels & {"architecture", "feature", "strong"}:
        score += 1
    if labels & {"document", "reconcile", "docs", "test"}:
        score -= 2
    return score


def infer_feature_for_issue(
    issue: models.Issue,
    existing_issues: Sequence[models.Issue],
) -> Optional[str]:
    """
    Determines the best feature slug for a newly created issue:
      1. If `issue.feature` is already set, preserve it.
      2. Match existing project issues with a `feature` that share production `target_files`.
      3. Match domain keyword rules (checking title + target_files first, then description).
      4. Match existing project issues by title/token Jaccard (>= 0.35).
      5. Derive a clean slug from the primary production target file's parent module if available.
    """
    if issue.feature and issue.feature.strip():
        return issue.feature.strip()

    new_files = _norm_prod_files(issue.target_files)

    # 1. Inherit feature from existing issues touching the exact same production files
    if new_files:
        feat_votes: Counter[str] = Counter()
        for peer in existing_issues:
            if peer.id == issue.id or not peer.feature:
                continue
            overlap = new_files & _norm_prod_files(peer.target_files)
            if overlap:
                feat_votes[peer.feature] += len(overlap)
        if feat_votes:
            return feat_votes.most_common(1)[0][0]

    # 2. Domain rules (title + target_files first, then description + citation + labels)
    primary = " ".join([issue.title or "", " ".join(issue.target_files or [])])
    secondary = " ".join(
        [issue.source_citation or "", issue.description or "", " ".join(issue.labels or [])]
    )
    for feat_name, pattern in _DOMAIN_RULES:
        if pattern.search(primary):
            return feat_name
    for feat_name, pattern in _DOMAIN_RULES:
        if pattern.search(secondary):
            return feat_name

    # 3. Lexical overlap with existing featured issues in the same project
    new_toks = _tokens(f"{issue.title} {issue.source_citation or ''}")
    if new_toks:
        best_feat: Optional[str] = None
        best_score = 0.0
        for peer in existing_issues:
            if peer.id == issue.id or not peer.feature:
                continue
            peer_toks = _tokens(f"{peer.title} {peer.source_citation or ''}")
            if not peer_toks:
                continue
            inter = len(new_toks & peer_toks)
            union = len(new_toks | peer_toks)
            score = inter / union if union else 0.0
            if score >= 0.35 and score > best_score:
                best_score = score
                best_feat = peer.feature
        if best_feat:
            return best_feat

    # 4. Path-derived fallback for arbitrary repositories (e.g. src/payments/stripe.py -> payments)
    for f in sorted(new_files):
        parts = [p for p in f.split("/") if p and p not in ("src", "app", "lib", "backend", "frontend", "plugins", "packages")]
        if len(parts) >= 2:
            slug = re.sub(r"[^a-z0-9]+", "-", parts[0].lower()).strip("-")
            if len(slug) >= 3:
                return slug

    return None


def extract_explicit_dependency_ids(
    description: str,
    valid_open_ids: set[str],
    self_id: str,
) -> List[str]:
    """Extracts explicit `ISS-xxx` prerequisite references from `Depends on:` / `Blocked by:` lines."""
    found: List[str] = []
    for line in (description or "").splitlines():
        if not DEPENDS_LINE_RE.search(line):
            continue
        segment = line
        m_unb = re.search(r";\s*unblocks\b", line, re.IGNORECASE)
        if m_unb:
            segment = line[: m_unb.start()]
        if re.search(r"\b(independent|standalone|none)\b", segment, re.IGNORECASE):
            continue
        for m in ISS_ID_RE.finditer(segment):
            ref = m.group(1).upper()
            if ref != self_id and ref in valid_open_ids and ref not in found:
                found.append(ref)
    return found


def infer_dependencies_for_new_issue(
    issue: models.Issue,
    existing_open_issues: Sequence[models.Issue],
    *,
    max_inferred: int = 2,
) -> List[Tuple[str, models.DependencySource, str]]:
    """
    Infers conservative hard prerequisites `(depends_on_id, source, rationale)` for a newly created issue:
      1. Explicit `ISS-xxx` references on `Depends on:` / `Blocked by:` lines -> `DependencySource.PARSED`.
      2. Existing open foundational anchor issue sharing a non-test production `target_file`
         within the same `feature` -> `DependencySource.INFERRED`.
    """
    candidates: List[Tuple[str, models.DependencySource, str]] = []
    seen_ids: set[str] = set(issue.depends_on or [])
    open_by_id: Dict[str, models.Issue] = {
        p.id: p for p in existing_open_issues if p.id != issue.id
    }
    valid_open_ids = set(open_by_id.keys())

    # 1. Explicit parsed ISS-xxx references
    for dep_id in extract_explicit_dependency_ids(issue.description, valid_open_ids, issue.id):
        if dep_id in seen_ids:
            continue
        seen_ids.add(dep_id)
        candidates.append(
            (
                dep_id,
                models.DependencySource.PARSED,
                f"Explicit dependency reference to {dep_id} in issue description",
            )
        )
        if len(candidates) >= max_inferred:
            return candidates

    # 2. Shared non-test production target_files within the same feature
    new_files = _norm_prod_files(issue.target_files)
    if not new_files or not issue.feature:
        return candidates

    matching_peers: List[Tuple[models.Issue, str]] = []
    for peer in open_by_id.values():
        if peer.id in seen_ids or peer.feature != issue.feature:
            continue
        overlap = sorted(new_files & _norm_prod_files(peer.target_files))
        if not overlap:
            continue
        if _foundational_score(peer) >= 1 or len(peer.blocks) >= 1:
            matching_peers.append((peer, overlap[0]))

    # Prefer peers that already act as foundational anchors (or higher priority / older ID)
    matching_peers.sort(
        key=lambda item: (
            -len(item[0].blocks),
            -_foundational_score(item[0]),
            models.PRIORITY_RANK[item[0].priority],
            item[0].id,
        )
    )
    for peer, shared_file in matching_peers:
        if len(candidates) >= max_inferred:
            break
        if peer.id in seen_ids:
            continue
        seen_ids.add(peer.id)
        candidates.append(
            (
                peer.id,
                models.DependencySource.INFERRED,
                f"Shares production file `{shared_file}` in feature `{issue.feature}` with prerequisite {peer.id}",
            )
        )

    return candidates

