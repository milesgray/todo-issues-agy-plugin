import sys
from pathlib import Path

import pytest

PLUGIN_DIR = Path(__file__).resolve().parent.parent
if str(PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(PLUGIN_DIR))

from todo_issues_core import enrichment, models


def _make_issue(
    id: str = "ISS-100",
    title: str = "Generic task",
    description: str = "",
    status: models.IssueStatus = models.IssueStatus.READY,
    priority: models.IssuePriority = models.IssuePriority.MEDIUM,
    feature: str | None = None,
    target_files: list[str] | None = None,
    labels: list[str] | None = None,
    source_citation: str | None = None,
    depends_on: list[str] | None = None,
    blocks: list[str] | None = None,
) -> models.Issue:
    return models.Issue(
        id=id,
        title=title,
        description=description,
        status=status,
        priority=priority,
        feature=feature,
        target_files=target_files or [],
        labels=labels or [],
        source_citation=source_citation,
        depends_on=depends_on or [],
        blocks=blocks or [],
    )


class TestIsIgnoredSharedFile:
    @pytest.mark.parametrize(
        "path",
        [
            "",
            "   ",
            "README.md",
            "docs/guide.mdx",
            "notes.txt",
            "package.json",
            "poetry.lock",
            "config.yaml",
            "config.yml",
            "pyproject.toml",
            "tests/test_api.py",
            "pkg/tests/unit.py",
            "src/test_helper.py",
            "src/conftest.py",
            "web/src/App.test.jsx",
            "web/src/utils.spec.ts",
        ],
    )
    def test_ignored_paths(self, path: str):
        assert enrichment.is_ignored_shared_file(path) is True

    @pytest.mark.parametrize(
        "path",
        [
            "src/payments/stripe.py",
            "todo_issues_core/storage.py",
            "web/src/App.jsx",
            "api.py",
        ],
    )
    def test_production_paths_not_ignored(self, path: str):
        assert enrichment.is_ignored_shared_file(path) is False


class TestInferFeatureForIssue:
    def test_preserves_existing_feature(self):
        issue = _make_issue(feature="  custom-feature  ", title="Add stripe billing")
        assert enrichment.infer_feature_for_issue(issue, []) == "custom-feature"

    def test_inherits_feature_from_shared_production_files(self):
        peer1 = _make_issue(
            id="ISS-1",
            feature="feat-alpha",
            target_files=["src/core/engine.py", "tests/test_engine.py"],
        )
        peer2 = _make_issue(
            id="ISS-2",
            feature="feat-beta",
            target_files=["src/core/other.py"],
        )
        new_issue = _make_issue(
            id="ISS-3",
            title="Refactor engine",
            target_files=["./src/core/engine.py", "README.md"],
        )
        assert enrichment.infer_feature_for_issue(new_issue, [peer1, peer2]) == "feat-alpha"

    def test_domain_rules_primary_before_secondary(self):
        issue = _make_issue(
            title="Harden keychain encryption",
            description="Also touches railway migration",
        )
        assert enrichment.infer_feature_for_issue(issue, []) == "security-and-encryption"

    def test_domain_rules_fallback_to_secondary(self):
        issue = _make_issue(
            title="Update background job",
            description="Fix sqlalchemy migration in alembic",
        )
        assert enrichment.infer_feature_for_issue(issue, []) == "backend-infra-and-docs"

    def test_lexical_jaccard_overlap_with_peer(self):
        peer = _make_issue(
            id="ISS-10",
            feature="custom-search-engine",
            title="Index inverted posting lists",
            source_citation="search_index.py",
        )
        new_issue = _make_issue(
            id="ISS-11",
            title="Optimize inverted posting lists",
            source_citation="search_index.py",
        )
        assert enrichment.infer_feature_for_issue(new_issue, [peer]) == "custom-search-engine"

    def test_path_derived_fallback(self):
        issue = _make_issue(
            title="Handle webhook",
            target_files=["src/payments/webhook.py"],
        )
        assert enrichment.infer_feature_for_issue(issue, []) == "payments"

    def test_returns_none_when_no_signal(self):
        issue = _make_issue(title="Miscellaneous cleanup", target_files=["README.md"])
        assert enrichment.infer_feature_for_issue(issue, []) is None


class TestExtractExplicitDependencyIds:
    def test_extracts_from_depends_and_blocked_by_lines(self):
        desc = (
            "Some context\n"
            "**Depends on**: ISS-10, ISS-11\n"
            "Blocked by: iss-12; unblocks ISS-99\n"
            "Depends on: ISS-100 (self) and ISS-999 (closed)\n"
        )
        result = enrichment.extract_explicit_dependency_ids(
            desc, valid_open_ids={"ISS-10", "ISS-11", "ISS-12", "ISS-99"}, self_id="ISS-100"
        )
        assert result == ["ISS-10", "ISS-11", "ISS-12"]

    def test_skips_independent_standalone_none_lines(self):
        desc = (
            "Depends on: independent\n"
            "Blocked by: none (ISS-10)\n"
            "Depends on: standalone\n"
        )
        result = enrichment.extract_explicit_dependency_ids(
            desc, valid_open_ids={"ISS-10"}, self_id="ISS-100"
        )
        assert result == []


class TestInferDependenciesForNewIssue:
    def test_explicit_parsed_dependencies_respect_max_inferred(self):
        open_issues = [
            _make_issue(id="ISS-1"),
            _make_issue(id="ISS-2"),
            _make_issue(id="ISS-3"),
        ]
        new_issue = _make_issue(
            id="ISS-10",
            description="Depends on: ISS-1, ISS-2, ISS-3",
        )
        deps = enrichment.infer_dependencies_for_new_issue(
            new_issue, open_issues, max_inferred=2
        )
        assert len(deps) == 2
        assert deps[0][0] == "ISS-1"
        assert deps[0][1] == models.DependencySource.PARSED
        assert deps[1][0] == "ISS-2"
        assert deps[1][1] == models.DependencySource.PARSED

    def test_infers_foundational_peer_sharing_production_file_in_same_feature(self):
        foundational = _make_issue(
            id="ISS-1",
            title="Implement core router",
            feature="routing",
            priority=models.IssuePriority.HIGH,
            target_files=["src/router.py"],
            blocks=["ISS-2"],
        )
        non_foundational = _make_issue(
            id="ISS-3",
            title="Document router",
            feature="routing",
            status=models.IssueStatus.BACKLOG,
            target_files=["src/router.py"],
            labels=["docs"],
        )
        other_feature = _make_issue(
            id="ISS-4",
            title="Create router middleware",
            feature="middleware",
            target_files=["src/router.py"],
        )
        new_issue = _make_issue(
            id="ISS-10",
            title="Wire router metrics",
            feature="routing",
            target_files=["src/router.py"],
        )
        deps = enrichment.infer_dependencies_for_new_issue(
            new_issue, [foundational, non_foundational, other_feature]
        )
        assert len(deps) == 1
        dep_id, source, rationale = deps[0]
        assert dep_id == "ISS-1"
        assert source == models.DependencySource.INFERRED
        assert "src/router.py" in rationale
