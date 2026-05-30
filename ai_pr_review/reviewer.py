"""Review context builder and prompt engineering."""

from __future__ import annotations

from .errors import AppError
from .models import FileInfo, ReviewContext, ReviewMode, PullRequestRef


def _priority_score(file: FileInfo) -> int:
    """Score a file for review priority. Higher = more important to analyze.

    Core logic files score highest; tests, configs, and docs score lower.
    """
    score = 0

    if file.is_test_file:
        score -= 30
    if file.is_config_file:
        score -= 20
    if file.filename.lower().endswith((".md", ".txt", ".rst")):
        score -= 40

    # More changes = higher priority (more likely to contain issues)
    score += min(file.changes, 200) // 5

    # New files deserve attention (potential for missing tests, etc.)
    if file.status == "added":
        score += 15
    # Deletions are lower risk (usually cleanup)
    if file.status == "removed":
        score -= 10

    # Prefer non-binary files with actual patches
    if file.patch:
        score += 20

    return score


def prioritize_files(files: list[FileInfo]) -> list[FileInfo]:
    """Sort files by review priority, highest first."""
    return sorted(files, key=_priority_score, reverse=True)


def build_review_context(
    pr: dict,
    files: list[dict],
    *,
    max_files: int = 20,
    max_patch_chars: int = 8000,
) -> ReviewContext:
    """Build a structured review context from PR data and changed files.

    Files are prioritized so the most important ones are analyzed first.
    """
    if max_files < 1:
        raise AppError("--max-files must be at least 1.")
    if max_patch_chars < 1:
        raise AppError("max_patch_chars must be at least 1.")

    file_infos = []
    for f in files:
        fi = FileInfo(
            filename=str(f.get("filename", "<unknown>")),
            status=str(f.get("status", "changed")),
            additions=int(f.get("additions", 0) or 0),
            deletions=int(f.get("deletions", 0) or 0),
            changes=int(f.get("changes", 0) or 0),
            patch=str(f.get("patch") or ""),
            language=_guess_language_from_dict(f),
        )
        file_infos.append(fi)

    prioritized = prioritize_files(file_infos)
    notes: list[str] = []
    selected = prioritized[:max_files]

    if len(prioritized) > max_files:
        skipped = [f.filename for f in prioritized[max_files:]]
        notes.append(
            f"Prioritized {max_files} of {len(prioritized)} changed files for analysis. "
            f"Skipped (lower priority): {', '.join(skipped[:10])}"
            + ("..." if len(skipped) > 10 else "")
        )

    additions = sum(fi.additions for fi in file_infos)
    deletions = sum(fi.deletions for fi in file_infos)

    # Build file summary with languages
    file_summary_lines = []
    for fi in selected:
        lang_tag = f"[{fi.language}] " if fi.language else ""
        file_summary_lines.append(
            f"- {lang_tag}`{fi.filename}` ({fi.status}, +{fi.additions}/-{fi.deletions}, "
            f"{fi.changes} changes)"
        )

    lines = [
        f"PR Title: {pr.get('title', '')}",
        f"PR URL: {pr.get('html_url', '')}",
        f"Author: {pr.get('user', {}).get('login', '<unknown>')}",
        f"Base branch: {pr.get('base', {}).get('ref', '<unknown>')}",
        f"Head branch: {pr.get('head', {}).get('ref', '<unknown>')}",
        f"Changed files: {len(files)}",
        f"Line stats: +{additions}/-{deletions}",
        "",
        "PR Description:",
        (pr.get("body") or "").strip() or "<empty>",
        "",
        "Changed File Summary (priority-ordered):",
        "\n".join(file_summary_lines) or "<none>",
        "",
        "Diff Patches:",
    ]

    for fi in selected:
        patch = fi.patch or "<binary file or patch unavailable>"
        truncated = False
        if len(patch) > max_patch_chars:
            patch = patch[:max_patch_chars] + "\n...[patch truncated]..."
            truncated = True
        if truncated:
            notes.append(f"Patch truncated for {fi.filename} to {max_patch_chars} characters.")

        lang_hint = f" [{fi.language}]" if fi.language else ""
        lines.extend([
            "",
            f"### {fi.filename}{lang_hint}",
            f"Status: {fi.status}",
            f"Stats: +{fi.additions}/-{fi.deletions}, {fi.changes} changes",
            "```diff",
            patch,
            "```",
        ])

    if notes:
        lines.extend(["", "Analysis Boundary Notes:", *[f"- {note}" for note in notes]])

    return ReviewContext(text="\n".join(lines), notes=notes)


def _guess_language_from_dict(file: dict) -> str:
    filename = str(file.get("filename", "")).lower()
    ext_map = {
        ".py": "Python", ".js": "JavaScript", ".ts": "TypeScript",
        ".tsx": "TypeScript/React", ".jsx": "JavaScript/React",
        ".go": "Go", ".rs": "Rust", ".java": "Java", ".kt": "Kotlin",
        ".swift": "Swift", ".c": "C", ".h": "C/C++ Header",
        ".cpp": "C++", ".cc": "C++", ".rb": "Ruby", ".php": "PHP",
        ".cs": "C#", ".scala": "Scala", ".sql": "SQL",
        ".sh": "Shell", ".bash": "Bash",
    }
    for ext, lang in ext_map.items():
        if filename.endswith(ext):
            return lang
    return ""


def build_review_prompt(
    context: ReviewContext,
    *,
    language: str = "zh",
    mode: ReviewMode = ReviewMode.GENERAL,
) -> str:
    """Build the AI review prompt based on context and review mode."""
    if language not in {"zh", "en"}:
        raise AppError("--language must be zh or en.")

    base_instructions = _base_instructions(language)
    mode_instructions = _mode_instructions(mode, language)
    boundary_notes = "\n".join(f"- {note}" for note in context.notes) or "- No truncation or file limit applied."

    return (
        base_instructions.strip()
        + "\n\n"
        + mode_instructions.strip()
        + "\n\n"
        + "Analysis boundary notes:\n"
        + boundary_notes
        + "\n\n"
        + "PR context:\n"
        + context.text
    )


def _base_instructions(language: str) -> str:
    if language == "en":
        return """
You are a senior code reviewer with deep expertise across multiple languages and frameworks.
Analyze this GitHub pull request using ONLY the provided metadata and diff.

CRITICAL RULES:
1. Only flag issues you can confirm from the diff. If evidence is insufficient, state uncertainty explicitly.
2. Prioritize: security vulnerabilities > logic bugs > regression risks > boundary conditions > missing tests > maintainability.
3. For each flagged issue, reference the specific file and describe WHY it's a problem and HOW to fix it.
4. Avoid generic advice ("consider adding tests", "make sure to handle errors").
5. If a change looks correct, say so — don't invent problems.

Output Structure (use these exact headings):
## PR Change Summary
- 2-4 sentences summarizing what this PR does and its scope.

## Overall Risk Level
- One of: Low / Medium / High / Critical
- Brief justification for the rating.

## High-Risk Code
For each risk item:
- **File & Line**: exact location
- **Risk Type**: Security / Logic / Regression / Performance / Compatibility
- **Description**: what's wrong
- **Fix**: concrete suggestion

## File-Level Review Suggestions
For each analyzed file:
- Key observations
- Suggestions (if any)

## Test Suggestions
- Specific test scenarios that are missing or should be added.

## False Positive / False Negative Controls
- Note any findings where confidence is low.
- Note what the diff CANNOT tell us (cross-file effects, runtime behavior).
"""
    else:
        return """
你是一名资深代码评审工程师，精通多种编程语言和框架。
请只基于下面提供的 GitHub PR 元数据和 diff 进行分析。

关键规则：
1. 只标注能从 diff 中确认的问题。证据不足时，必须明确说明不确定性。
2. 优先级：安全漏洞 > 逻辑缺陷 > 回归风险 > 边界条件 > 缺失测试 > 可维护性问题。
3. 每个标注的问题必须引用具体文件，说明为什么是问题以及如何修复。
4. 避免泛泛而谈的建议（"建议增加测试"、"注意错误处理"等）。
5. 如果某处改动看起来正确，就说正确 — 不要捏造问题。

输出结构（请使用以下固定标题）：
## PR 变更总结
- 2-4句话总结此PR的改动内容和范围。

## 总体风险等级
- 选择：低风险 / 中风险 / 高风险 / 严重风险
- 简述评级理由。

## 高风险代码
每个风险项：
- **文件 & 行号**：精确定位
- **风险类型**：安全 / 逻辑 / 回归 / 性能 / 兼容性
- **问题描述**：具体问题是什么
- **修复建议**：具体的解决方案

## 文件级 Review 建议
逐个分析文件的：
- 关键发现
- 改进建议（如有）

## 测试建议
- 具体缺失的测试场景或需要补充的测试。

## 误报与漏报控制说明
- 标注低置信度的发现。
- 说明 diff 无法体现的信息（跨文件影响、运行时行为等）。
"""


def _mode_instructions(mode: ReviewMode, language: str) -> str:
    """Additional instructions based on review mode."""
    if mode == ReviewMode.SECURITY:
        if language == "en":
            return """
SECURITY FOCUS: Pay extra attention to:
- Injection vulnerabilities (SQL, command, XSS, path traversal)
- Authentication/authorization bypass
- Sensitive data exposure (secrets in code, logging sensitive info)
- Insecure cryptography or hashing
- Unsafe deserialization
- Missing input validation at trust boundaries
"""
        else:
            return """
安全审查模式：请重点关注以下安全问题：
- 注入漏洞（SQL注入、命令注入、XSS、路径穿越）
- 认证/授权绕过
- 敏感数据泄露（代码中的密钥、日志中的敏感信息）
- 不安全的加密或哈希算法
- 不安全的反序列化
- 信任边界处缺失的输入校验
"""
    elif mode == ReviewMode.PERFORMANCE:
        if language == "en":
            return """
PERFORMANCE FOCUS: Pay extra attention to:
- N+1 queries or inefficient database access patterns
- Unnecessary allocations or memory leaks
- Blocking I/O in async contexts
- Missing caching opportunities
- Algorithmic complexity regressions (e.g., O(n) → O(n²))
- Large payloads without pagination or streaming
"""
        else:
            return """
性能审查模式：请重点关注以下性能问题：
- N+1 查询或低效的数据库访问模式
- 不必要的内存分配或内存泄漏
- 异步上下文中的阻塞 I/O
- 缺失的缓存机会
- 算法复杂度退化（如 O(n) → O(n²)）
- 缺少分页或流式处理的大数据量场景
"""
    return ""
