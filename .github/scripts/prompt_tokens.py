# /// script
# requires-python = ">=3.10"
# dependencies = ["pyyaml==6.0.3", "tiktoken==0.12.0"]
# ///
"""校验专家版本和各提示词模板的 token 增幅。"""

import argparse
import re
import subprocess

import tiktoken
import yaml

THRESHOLD_PERCENT = 50
PROMPT_FIELDS = {
    "systemPrompt",
    "multipleSystemPrompt",
    "prompt",
    "multiplePrompt",
    "subtitlePrompt",
    "taskSystemPrompt",
    "userPrompt",
    "protocolSystemPrompt",
}


def git(*args):
    return subprocess.check_output(["git", *args], text=True)


def prompts(config, prefix=""):
    for key, value in config.items():
        # 保留版本限定后缀，避免将不同扩展版本的提示词合并统计。
        # 部分历史配置将 multiplePrompt:（带冒号）写作键名。
        field = key.partition(".")[0].removesuffix(":")
        if field in PROMPT_FIELDS or field == "env":
            yield prefix + key, value
        elif key == "aiBatch" and isinstance(value, dict):
            yield from prompts(value, prefix + "aiBatch.")
        elif key == "langOverrides" and isinstance(value, list):
            for override in value:
                yield from prompts(
                    override, f"{prefix}langOverrides[{override['id']}]."
                )


def escape(value):
    # 文件名与字段名来自 PR，不能让它们改变 Actions 指令的结构。
    return (
        value.replace("%", "%25")
        .replace("\r", "%0D")
        .replace("\n", "%0A")
        .replace(":", "%3A")
        .replace(",", "%2C")
    )


def version_number(version):
    if not isinstance(version, str) or not re.fullmatch(
        r"[0-9]+\.[0-9]+\.[0-9]+", version
    ):
        raise ValueError("version 必须是三段数字，例如 1.1.9。")
    major, minor, patch = map(int, version.split("."))
    # 与扩展 utils/compare_version.ts 的进位规则一致。
    return major * 10000 + minor * 100 + patch


def check_version(previous, current, changed_fields):
    new = version_number(current.get("version"))
    if previous is None:
        return
    old = version_number(previous.get("version"))
    if new < old:
        raise ValueError(
            f"version 不能回退（{previous['version']} → {current['version']}）。"
            "回退提示词时也要发布更高版本。"
        )
    if new == old and changed_fields:
        raise ValueError(
            f"{', '.join(changed_fields)} 已变化，请将 version 升至高于 {previous['version']} 的版本。"
        )


def changed_experts(base, head):
    # 新分支首次推送没有旧提交，使用空树检查新增专家的版本格式。
    if base == "0" * 40:
        base = git("hash-object", "-t", "tree", "/dev/null").strip()
    # 按专家 id 匹配两侧的配置，文件改名或切换 YAML 后缀仍可比较。
    diff = git(
        "diff",
        "--name-status",
        "--no-renames",
        "-z",
        base,
        head,
        "--",
        ":(glob)plugins/*.yml",
        ":(glob)plugins/*.yaml",
    )
    entries = iter(diff.split("\0")[:-1])
    before = {}
    after = []
    for status, path in zip(entries, entries, strict=True):
        if status != "A":
            config = yaml.safe_load(git("show", f"{base}:{path}"))
            before[config["id"]] = config
        if status != "D":
            config = yaml.safe_load(git("show", f"{head}:{path}"))
            after.append((path, config))
    for path, config in after:
        yield path, before.get(config["id"]), config


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base")
    parser.add_argument("head", nargs="?", default="HEAD")
    args = parser.parse_args()
    encoding = None
    version_errors = 0
    token_errors = 0
    for path, original, current in changed_experts(args.base, args.head):
        before = dict(prompts(original or {}))
        after = dict(prompts(current))
        changed = sorted(
            k
            for k in before.keys() | after.keys()
            if k not in before or k not in after or before[k] != after[k]
        )
        try:
            check_version(original, current, changed)
        except ValueError as error:
            version_errors += 1
            print(
                f"::error file={escape(path)},title=专家版本校验失败::{escape(str(error))}"
            )

        for field in changed:
            previous = before.get(field)
            prompt = after.get(field)
            if (
                not isinstance(previous, str)
                or not previous
                or not isinstance(prompt, str)
            ):
                continue
            if encoding is None:
                encoding = tiktoken.get_encoding("o200k_base")
            old = len(encoding.encode_ordinary(previous))
            new = len(encoding.encode_ordinary(prompt))
            delta = new - old
            if delta * 100 > old * THRESHOLD_PERCENT:
                token_errors += 1
                print(
                    f"::error file={escape(path)},title=token 大幅消耗::"
                    f"{escape(field)} 从 {old} 增至 {new} token（+{delta * 100 / old:.1f}%），"
                    f"超过 {THRESHOLD_PERCENT}% 上限。请将模板精简至 "
                    f"{old * (100 + THRESHOLD_PERCENT) // 100} token 以内（按 o200k_base 估算）。"
                )
    print(
        f"版本错误 {version_errors} 个，提示词 token 增幅超过 {THRESHOLD_PERCENT}% 的字段共 {token_errors} 个。"
    )
    return 1 if version_errors or token_errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
