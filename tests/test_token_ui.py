"""Tests for the token tracking UI (React + Vite sources under web/src)."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parents[1]
SRC = PLUGIN_DIR / "web" / "src"
FORMAT_JS = SRC / "lib" / "format.js"


def _read(rel: str) -> str:
    return (SRC / rel).read_text(encoding="utf-8")


def _run_format_node(expr: str) -> dict:
    script = (
        f"import({json.dumps(FORMAT_JS.as_uri())}).then(t => "
        f"process.stdout.write(JSON.stringify({expr})));"
    )
    proc = subprocess.run(
        ["node", "--input-type=commonjs", "-e", script],
        capture_output=True, text=True, timeout=30, check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_list_view_has_tokens_column():
    jsx = _read("components/board/ListView.jsx")
    header = re.search(r"<thead>(.*?)</thead>", jsx, re.DOTALL).group(1)
    assert "<th>Tokens</th>" in header
    assert len(re.findall(r"<th\b", header)) == 9
    assert "TokenBadge" in jsx


def test_detail_modal_hosts_token_breakdown():
    assert "TokenBreakdown" in _read("components/IssueDetailModal.jsx")


def test_style_css_token_classes():
    css = _read("style.css")
    for selector in (
        ".ti-token-badge",
        ".ti-token-badge.live",
        ".ti-token-badge.zero",
        ".ti-token-pulse-dot",
        "@keyframes tiTokenPulse",
        ".ti-drawer-tokens-card",
    ):
        assert selector in css, f"Missing {selector} in web/src/style.css"


def test_live_token_polling_contract():
    js = _read("store/AppContext.jsx")
    assert "/tokens/live" in js
    assert "include_recent_seconds" in js
    assert "diagram_status" in _read("lib/format.js")


def test_format_token_count_and_tooltip_via_node():
    res = _run_format_node(
        """({
          n: t.formatTokenCount(null), z: t.formatTokenCount(0), neg: t.formatTokenCount(-10),
          s: t.formatTokenCount(42), e999: t.formatTokenCount(999), e1k: t.formatTokenCount(1000),
          k: t.formatTokenCount(15420), e1m: t.formatTokenCount(1000000), m: t.formatTokenCount(2345678),
          tip: t.formatTokenTooltip({total_tokens: 1234567, input_tokens: 1000000,
            cache_read_tokens: 200000, output_tokens: 34567, conversation_count: 3, step_count: 42}),
          live: t.isIssueLive({status: 'planning'}), idle: t.isIssueLive({status: 'done'}),
          diag: t.isIssueLive({status: 'done', diagram_status: 'generating'}),
        })"""
    )
    assert res["n"] == res["z"] == res["neg"] == "0 tok"
    assert res["s"] == "42 tok"
    assert res["e999"] == "999 tok"
    assert res["e1k"] == "1.0k tok"
    assert res["k"] == "15.4k tok"
    assert res["e1m"] == "1.00M tok"
    assert res["m"] == "2.35M tok"
    for line in ("Total: 1,234,567", "Input: 1,000,000", "Cache Read: 200,000",
                 "Output: 34,567", "Conversations: 3", "Steps: 42"):
        assert line in res["tip"]
    assert res["live"] is True and res["idle"] is False and res["diag"] is True
