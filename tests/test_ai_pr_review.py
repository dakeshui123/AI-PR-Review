import json
import unittest
from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError

import ai_pr_review as app
from ai_pr_review.models import FileInfo, OutputFormat, ReviewMode
from ai_pr_review.reviewer import build_review_context as new_build_context
from ai_pr_review.reviewer import build_review_prompt as new_build_prompt
from ai_pr_review.reviewer import prioritize_files
from ai_pr_review.report import render_report
from ai_pr_review.github_client import GitHubClient
from ai_pr_review.ai_client import AIClient
from ai_pr_review.config import load_ai_config
from ai_pr_review.errors import ConfigError, GitHubError, NetworkError, AIProviderError


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return BytesIO(json.dumps(self.payload).encode("utf-8"))

    def __exit__(self, exc_type, exc, tb):
        return False


# ---------------------------------------------------------------------------
# Original tests (backward compatibility via ai_pr_review package)
# ---------------------------------------------------------------------------

class AiPrReviewTests(unittest.TestCase):
    def test_parse_pr_url_accepts_github_pull_request_urls(self):
        ref = app.parse_pr_url("https://github.com/openai/codex/pull/123/")
        self.assertEqual(ref.owner, "openai")
        self.assertEqual(ref.repo, "codex")
        self.assertEqual(ref.number, 123)
        self.assertEqual(ref.slug, "openai/codex#123")

    def test_parse_pr_url_rejects_non_pull_request_urls(self):
        with self.assertRaisesRegex(app.AppError, "GitHub PR URL"):
            app.parse_pr_url("https://github.com/openai/codex/issues/123")

    def test_load_env_file_and_config_default_to_deepseek_flash(self):
        env_path = Path(__file__).parent / "fixtures" / "deepseek.env"
        values = app.load_env_file(env_path)
        config = app.load_config(values)
        self.assertEqual(config.api_key, "sk-test")
        self.assertEqual(config.model, "deepseek-v4-flash")
        self.assertEqual(config.base_url, "https://api.deepseek.com")

    def test_load_config_requires_api_key(self):
        with self.assertRaisesRegex(app.AppError, "DEEPSEEK_API_KEY"):
            app.load_config({})

    def test_build_review_context_limits_files_and_notes_truncation(self):
        pr = {
            "title": "Add payment flow",
            "body": "Implements checkout.",
            "base": {"ref": "main"},
            "head": {"ref": "feature/payments"},
            "html_url": "https://github.com/acme/shop/pull/7",
            "user": {"login": "dev"},
        }
        files = [
            {
                "filename": "app.py",
                "status": "modified",
                "additions": 4,
                "deletions": 1,
                "changes": 5,
                "patch": "@@ -1 +1 @@\n-" + ("old" * 1200) + "\n+" + ("new" * 1200),
            },
            {
                "filename": "tests/test_app.py",
                "status": "added",
                "additions": 3,
                "deletions": 0,
                "changes": 3,
                "patch": "@@ -0,0 +1 @@\n+def test_checkout(): pass",
            },
        ]
        context = app.build_review_context(pr, files, max_files=1, max_patch_chars=120)
        self.assertIn("Add payment flow", context.text)
        self.assertIn("app.py", context.text)
        self.assertNotIn("tests/test_app.py", context.text)
        self.assertTrue(any("Only analyzed first 1" in note for note in context.notes))
        self.assertTrue(any("Patch truncated" in note for note in context.notes))

    def test_build_review_prompt_requests_structured_review_in_chinese(self):
        context = app.ReviewContext(
            text="PR Title: Fix cache\nChanged files:\n- cache.py",
            notes=["Only analyzed first 1 of 2 changed files."],
        )
        prompt = app.build_review_prompt(context, language="zh")
        self.assertIn("PR 变更总结", prompt)
        self.assertIn("高风险代码", prompt)
        self.assertIn("测试建议", prompt)
        self.assertIn("Only analyzed first 1", prompt)

    def test_render_markdown_report_contains_metadata_ai_review_and_boundaries(self):
        ref = app.PullRequestRef("acme", "shop", 7)
        pr = {
            "title": "Fix checkout",
            "html_url": "https://github.com/acme/shop/pull/7",
            "base": {"ref": "main"},
            "head": {"ref": "fix/checkout"},
            "user": {"login": "alice"},
        }
        files = [{"filename": "checkout.py", "additions": 10, "deletions": 2, "changes": 12}]
        markdown = app.render_markdown_report(
            ref=ref, pr=pr, files=files,
            review_text="## PR 变更总结\n修复结算。\n## 高风险代码\n无明显高风险。",
            context_notes=["Only analyzed first 1 of 2 changed files."],
            model="deepseek-v4-flash",
        )
        self.assertIn("# AI PR Review: acme/shop#7", markdown)
        self.assertIn("Fix checkout", markdown)
        self.assertIn("deepseek-v4-flash", markdown)
        self.assertIn("checkout.py", markdown)
        self.assertIn("AI 分析边界", markdown)
        self.assertIn("Only analyzed first 1", markdown)

    def test_deepseek_client_posts_openai_compatible_chat_completion(self):
        captured = {}

        def fake_urlopen(request, timeout=None):
            captured["url"] = request.full_url
            captured["headers"] = dict(request.header_items())
            captured["payload"] = json.loads(request.data.decode("utf-8"))
            captured["timeout"] = timeout
            return FakeResponse({
                "choices": [{"message": {"content": "## PR 变更总结\nLooks reasonable."}}]
            })

        client = app.DeepSeekClient(
            config=app.DeepSeekConfig(
                api_key="sk-test", model="deepseek-v4-flash",
                base_url="https://api.deepseek.com",
            ),
            urlopen=fake_urlopen,
        )
        result = client.review("Review this PR")
        self.assertEqual(result, "## PR 变更总结\nLooks reasonable.")
        self.assertEqual(captured["url"], "https://api.deepseek.com/chat/completions")
        self.assertEqual(captured["payload"]["model"], "deepseek-v4-flash")
        self.assertEqual(captured["payload"]["messages"][-1]["content"], "Review this PR")
        self.assertIn("Bearer sk-test", captured["headers"]["Authorization"])
        self.assertEqual(captured["timeout"], 60)

    def test_fetch_github_json_converts_http_errors_to_actionable_errors(self):
        def fake_urlopen(_request, timeout=None):
            raise HTTPError(
                url="https://api.github.com/repos/acme/shop/pulls/7",
                code=404, msg="Not Found", hdrs=None,
                fp=BytesIO(b'{"message": "Not Found"}'),
            )
        with self.assertRaisesRegex(app.AppError, "public PR"):
            app.fetch_github_json(
                "https://api.github.com/repos/acme/shop/pulls/7",
                urlopen=fake_urlopen,
            )

    def test_fetch_github_json_sends_optional_github_token(self):
        captured = {}
        def fake_urlopen(request, timeout=None):
            captured["headers"] = dict(request.header_items())
            return FakeResponse({"ok": True})
        app.fetch_github_json(
            "https://api.github.com/repos/acme/shop/pulls/7",
            urlopen=fake_urlopen, github_token="ghp-test",
        )
        self.assertEqual(captured["headers"]["Authorization"], "Bearer ghp-test")

    def test_default_report_path_uses_owner_repo_and_number(self):
        path = app.default_report_path(app.PullRequestRef("acme", "shop", 7))
        self.assertEqual(path, Path("reports") / "acme-shop-pr-7.md")


# ---------------------------------------------------------------------------
# New tests: models
# ---------------------------------------------------------------------------

class ModelsTests(unittest.TestCase):
    def test_file_info_test_detection(self):
        self.assertTrue(FileInfo("test_app.py", "modified", 1, 0, 1, "", "").is_test_file)
        self.assertTrue(FileInfo("src/app_test.py", "added", 5, 0, 5, "", "").is_test_file)
        self.assertFalse(FileInfo("src/app.py", "modified", 3, 2, 5, "", "").is_test_file)

    def test_file_info_config_detection(self):
        self.assertTrue(FileInfo("config.json", "modified", 1, 0, 1, "", "").is_config_file)
        self.assertTrue(FileInfo("pyproject.toml", "modified", 1, 0, 1, "", "").is_config_file)
        self.assertTrue(FileInfo("Dockerfile", "added", 10, 0, 10, "", "").is_config_file)
        self.assertFalse(FileInfo("src/main.py", "modified", 5, 2, 7, "", "Python").is_config_file)

    def test_review_mode_enum(self):
        self.assertEqual(ReviewMode.GENERAL.value, "general")
        self.assertEqual(ReviewMode.SECURITY.value, "security")
        self.assertEqual(ReviewMode.PERFORMANCE.value, "performance")

    def test_output_format_enum(self):
        self.assertEqual(OutputFormat.MARKDOWN.value, "markdown")
        self.assertEqual(OutputFormat.JSON.value, "json")


# ---------------------------------------------------------------------------
# New tests: file prioritization
# ---------------------------------------------------------------------------

class FilePrioritizationTests(unittest.TestCase):
    def test_core_logic_prioritized_over_tests(self):
        files = [
            FileInfo("tests/test_auth.py", "added", 50, 0, 50, "@@ test", "Python"),
            FileInfo("src/auth.py", "modified", 30, 10, 40, "@@ logic", "Python"),
        ]
        result = prioritize_files(files)
        self.assertEqual(result[0].filename, "src/auth.py")

    def test_test_files_deprioritized(self):
        files = [
            FileInfo("tests/test_util.py", "modified", 100, 0, 100, "@@ big", "Python"),
            FileInfo("src/util.py", "modified", 5, 2, 7, "@@ small", "Python"),
        ]
        result = prioritize_files(files)
        self.assertEqual(result[0].filename, "src/util.py")

    def test_markdown_files_deprioritized(self):
        files = [
            FileInfo("README.md", "modified", 200, 0, 200, "@@ docs", "Markdown"),
            FileInfo("src/core.py", "modified", 5, 1, 6, "@@ fix", "Python"),
        ]
        result = prioritize_files(files)
        self.assertEqual(result[0].filename, "src/core.py")

    def test_added_files_boosted_over_modified(self):
        files = [
            FileInfo("src/old.py", "modified", 10, 5, 15, "@@ old", "Python"),
            FileInfo("src/new.py", "added", 10, 0, 10, "@@ new", "Python"),
        ]
        result = prioritize_files(files)
        # New file should score higher (status="added" gives +15)
        self.assertEqual(result[0].filename, "src/new.py")


# ---------------------------------------------------------------------------
# New tests: enhanced review context
# ---------------------------------------------------------------------------

class EnhancedReviewContextTests(unittest.TestCase):
    def test_new_context_includes_file_prioritization(self):
        pr = {"title": "T", "body": "", "base": {"ref": "main"}, "head": {"ref": "f"},
              "html_url": "https://github.com/a/b/pull/1", "user": {"login": "x"}}
        files = [
            {"filename": "tests/test_x.py", "status": "added", "additions": 10,
             "deletions": 0, "changes": 10, "patch": "@@ test"},
            {"filename": "src/core.py", "status": "modified", "additions": 5,
             "deletions": 3, "changes": 8, "patch": "@@ core"},
        ]
        ctx = new_build_context(pr, files, max_files=1)
        # core.py should be chosen over test file (appears in diff patches)
        self.assertIn("src/core.py", ctx.text)
        # test_x.py appears in boundary notes (skipped), which is expected
        self.assertTrue(any("Prioritized" in n for n in ctx.notes))

    def test_new_context_handles_empty_description(self):
        pr = {"title": "T", "body": None, "base": {"ref": "main"}, "head": {"ref": "f"},
              "html_url": "https://github.com/a/b/pull/1", "user": {"login": "x"}}
        files = []
        ctx = new_build_context(pr, files)
        self.assertIn("<empty>", ctx.text)


# ---------------------------------------------------------------------------
# New tests: review modes
# ---------------------------------------------------------------------------

class ReviewModeTests(unittest.TestCase):
    def _make_ctx(self):
        return app.ReviewContext(text="PR Title: Fix\n- cache.py", notes=[])

    def test_security_mode_includes_injection_guidance(self):
        prompt = new_build_prompt(self._make_ctx(), language="zh", mode=ReviewMode.SECURITY)
        self.assertIn("注入", prompt)

    def test_performance_mode_includes_n_plus_one_guidance(self):
        prompt = new_build_prompt(self._make_ctx(), language="en", mode=ReviewMode.PERFORMANCE)
        self.assertIn("N+1", prompt)

    def test_general_mode_has_no_mode_specific_instructions(self):
        prompt = new_build_prompt(self._make_ctx(), language="zh", mode=ReviewMode.GENERAL)
        self.assertNotIn("注入", prompt)
        self.assertNotIn("N+1", prompt)


# ---------------------------------------------------------------------------
# New tests: JSON report
# ---------------------------------------------------------------------------

class JsonReportTests(unittest.TestCase):
    def setUp(self):
        self.ref = app.PullRequestRef("acme", "shop", 7)
        self.pr = {
            "title": "Fix checkout",
            "html_url": "https://github.com/acme/shop/pull/7",
            "base": {"ref": "main"}, "head": {"ref": "fix/checkout"},
            "user": {"login": "alice"},
        }

    def test_json_report_is_valid_json(self):
        files = [FileInfo("checkout.py", "modified", 10, 2, 12, "@@ patch", "Python")]
        result = render_report(
            ref=self.ref, pr=self.pr, files=files,
            review_text="Summary here.", context_notes=["Note 1"],
            model="deepseek-v4-flash", fmt=OutputFormat.JSON,
        )
        data = json.loads(result)
        self.assertEqual(data["pr"]["owner"], "acme")
        self.assertEqual(data["pr"]["repo"], "shop")
        self.assertEqual(data["stats"]["changed_files"], 1)
        self.assertEqual(data["files"][0]["filename"], "checkout.py")
        self.assertIn("Note 1", data["analysis_boundary"])

    def test_json_report_includes_language_and_test_metadata(self):
        files = [
            FileInfo("tests/test_x.py", "added", 5, 0, 5, "@@", "Python"),
            FileInfo("config.json", "modified", 1, 0, 1, "@@", "JSON"),
        ]
        result = render_report(
            ref=self.ref, pr=self.pr, files=files,
            review_text="OK.", context_notes=[], model="m", fmt=OutputFormat.JSON,
        )
        data = json.loads(result)
        self.assertTrue(data["files"][0]["is_test"])
        self.assertTrue(data["files"][1]["is_config"])

    def test_markdown_report_still_works(self):
        files = [FileInfo("checkout.py", "modified", 10, 2, 12, "@@ patch", "Python")]
        result = render_report(
            ref=self.ref, pr=self.pr, files=files,
            review_text="## Summary\nOK.", context_notes=[], model="m",
            fmt=OutputFormat.MARKDOWN,
        )
        self.assertIn("# AI PR Review: acme/shop#7", result)
        self.assertIn("checkout.py", result)


# ---------------------------------------------------------------------------
# New tests: GitHub client
# ---------------------------------------------------------------------------

class GitHubClientTests(unittest.TestCase):
    def test_github_client_adds_token_header(self):
        captured = {}

        def fake_urlopen(request, timeout=None):
            captured["headers"] = dict(request.header_items())
            return FakeResponse({"title": "PR", "user": {"login": "x"}})

        client = GitHubClient(token="ghp-test", urlopen=fake_urlopen)
        pr = client.fetch_pr(app.PullRequestRef("a", "b", 1))
        self.assertEqual(pr["title"], "PR")
        self.assertIn("Authorization", captured["headers"])
        self.assertEqual(captured["headers"]["Authorization"], "Bearer ghp-test")

    def test_github_client_404_raises_github_error(self):
        def fake_urlopen(request, timeout=None):
            raise HTTPError("url", 404, "Not Found", None, BytesIO(b"{}"))

        client = GitHubClient(urlopen=fake_urlopen)
        with self.assertRaises(GitHubError) as ctx:
            client.fetch_pr(app.PullRequestRef("a", "b", 1))
        self.assertEqual(ctx.exception.status_code, 404)

    def test_to_file_info_parses_language(self):
        raw = {"filename": "src/main.py", "status": "modified",
               "additions": 5, "deletions": 2, "changes": 7,
               "patch": "@@ -1 +1 @@"}
        fi = GitHubClient.to_file_info(raw)
        self.assertEqual(fi.filename, "src/main.py")
        self.assertEqual(fi.language, "Python")
        self.assertEqual(fi.additions, 5)


# ---------------------------------------------------------------------------
# New tests: AI client
# ---------------------------------------------------------------------------

class AIClientTests(unittest.TestCase):
    def test_ai_client_chat_returns_content(self):
        def fake_urlopen(request, timeout=None):
            return FakeResponse({
                "choices": [{"message": {"content": "Hello, world."}}]
            })

        client = AIClient(
            config=app.DeepSeekConfig(api_key="sk-x", model="m", base_url="https://api.x.com"),
            urlopen=fake_urlopen,
        )
        result = client.chat([{"role": "user", "content": "Hi"}])
        self.assertEqual(result, "Hello, world.")

    def test_ai_client_raises_on_empty_response(self):
        def fake_urlopen(request, timeout=None):
            return FakeResponse({
                "choices": [{"message": {"content": ""}}]
            })

        client = AIClient(
            config=app.DeepSeekConfig(api_key="sk-x", model="m", base_url="https://api.x.com"),
            urlopen=fake_urlopen,
        )
        with self.assertRaises(AIProviderError):
            client.chat([{"role": "user", "content": "Hi"}])


# ---------------------------------------------------------------------------
# New tests: config
# ---------------------------------------------------------------------------

class ConfigTests(unittest.TestCase):
    def test_load_ai_config_raises_on_missing_key(self):
        with self.assertRaises(ConfigError):
            load_ai_config({})

    def test_load_ai_config_defaults(self):
        config = load_ai_config({"DEEPSEEK_API_KEY": "sk-abc"})
        self.assertEqual(config.api_key, "sk-abc")
        self.assertEqual(config.model, "deepseek-v4-flash")
        self.assertEqual(config.base_url, "https://api.deepseek.com")

    def test_load_ai_config_custom_base_url(self):
        config = load_ai_config({
            "DEEPSEEK_API_KEY": "sk-abc",
            "DEEPSEEK_BASE_URL": "https://custom.api.com/v1",
        })
        self.assertEqual(config.base_url, "https://custom.api.com/v1")

    def test_chat_url_strips_trailing_slash(self):
        config = load_ai_config({
            "DEEPSEEK_API_KEY": "sk-abc",
            "DEEPSEEK_BASE_URL": "https://api.deepseek.com/",
        })
        self.assertEqual(config.chat_url, "https://api.deepseek.com/chat/completions")


# ---------------------------------------------------------------------------
# New tests: CLI argument parser
# ---------------------------------------------------------------------------

class CliArgTests(unittest.TestCase):
    def test_parser_accepts_all_new_flags(self):
        parser = app.build_arg_parser()
        args = parser.parse_args([
            "https://github.com/a/b/pull/1",
            "--mode", "security",
            "--format", "json",
            "--max-files", "10",
            "--max-patch-chars", "4000",
            "--language", "en",
            "--quiet",
        ])
        self.assertEqual(args.mode, "security")
        self.assertEqual(args.format, "json")
        self.assertEqual(args.max_files, 10)
        self.assertEqual(args.max_patch_chars, 4000)
        self.assertEqual(args.language, "en")
        self.assertTrue(args.quiet)

    def test_parser_rejects_invalid_mode(self):
        parser = app.build_arg_parser()
        with self.assertRaises(SystemExit):
            parser.parse_args(["https://github.com/a/b/pull/1", "--mode", "invalid"])

    def test_parser_rejects_invalid_format(self):
        parser = app.build_arg_parser()
        with self.assertRaises(SystemExit):
            parser.parse_args(["https://github.com/a/b/pull/1", "--format", "xml"])


if __name__ == "__main__":
    unittest.main()
