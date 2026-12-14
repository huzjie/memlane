"""从规则表生成 `docs/reference/rules.md`。

手写规则文档必然过期 —— 改了 `rules.py` 忘了改 md，读者就会照着不存在的
规则写提示词。所以这份文档由代码生成，并在 CI 里跑一次 `--check`：
只要生成结果与仓库里的 md 不一致就失败。

用法::

    python tools/gen_rules_doc.py            # 写入
    python tools/gen_rules_doc.py --check    # 只校验
"""

import io
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from memlane.compiler.rules import RULES  # noqa: E402

TARGET = os.path.join(ROOT, "docs", "reference", "rules.md")

HEADER = """\
# 规则表参考

> 本文件由 `tools/gen_rules_doc.py` 从 `memlane/compiler/rules.py` 生成。
> 不要手改 —— 改了会被 CI 的 `--check` 打回来。

规则表是**确定性**的：同样的输入永远给出同样的输出，没有模型调用。
这是刻意的取舍：抽错了要能指出是哪条规则干的，模型给不了这个。

共 **{count}** 条规则。

## 读取这张表

- **name** — 规则标识，会写进 claim 的 `note` 字段（`rule=<name>`），
  出问题时先在日志里搜它。
- **写入 key** — claim 落在哪个键上。同一 `(scope, key)` 只有一条 `current`，
  所以两条规则写同一个 key 就意味着它们互相取代。
- **priority** — 数值越小越优先。用来决定同一句里多条规则命中时谁先落地。
- **confidence** — 基础置信度。否定句会乘 0.75 降权，但不丢弃。
- **negatable** — 是否允许被判为否定。`False` 的规则（如 `pref.dont`）
  本身就是表达否定，再改写 key 就没有意义了。

## 否定句的 key 改写

命中被判为否定、且规则 `negatable=True` 时，key 会在**最后一段前**插入
`avoid`：`stack.database` → `stack.avoid.database`，
`deploy.forbidden_day` → `deploy.avoid.forbidden_day`。

不是整个换成 `constraint.avoid.<末段>` —— 那样会把领域前缀整条丢掉，
读侧按 `deploy.*` 检索时这条禁止令就再也找不到了。这个 bug 真实存在过，
症状是"禁止令记了，但查不到"。

## 规则一览

| # | name | key | category | priority | confidence | negatable |
| --- | --- | --- | --- | --- | --- | --- |
"""

FOOTER = """
## 同句多命中的处理

一句话里同一个 key 命中多次，按**两次命中之间有没有分句标点**决定：

- **跨分句**（中间有 `，；。？！`）→ 两条都留。
  「Web 层基于 FastAPI，别再上 Django」是两件独立的事：用什么、别用什么。
- **同分句内**（中间只有 `或/、/和`）→ 收敛成最后一条。
  「部署只能安排在周二或周四」应当记成周四。

一刀切"取最后一条"会让第一种场景丢掉用户明确说的技术选型；
一刀切"都留"会让第二种场景产出一条永远被立刻取代的垃圾 claim。
"""


def _escape(text: str) -> str:
    return text.replace("|", "\\|")


def render() -> str:
    ordered = sorted(RULES, key=lambda r: (r.category, r.priority, r.name))
    out = [HEADER.format(count=len(RULES))]
    for i, rule in enumerate(ordered, 1):
        out.append("| %d | `%s` | `%s` | %s | %d | %.2f | %s |\n" % (
            i, rule.name, rule.key_template, rule.category,
            rule.priority, rule.confidence,
            "是" if rule.negatable else "否"))
    out.append(FOOTER)

    # 分类统计，顺手给出"这个领域有多少条规则"
    by_cat = {}
    for rule in RULES:
        by_cat[rule.category] = by_cat.get(rule.category, 0) + 1
    out.append("\n## 分类统计\n\n")
    out.append("| category | 规则数 |\n| --- | --- |\n")
    for cat in sorted(by_cat):
        out.append("| %s | %d |\n" % (cat, by_cat[cat]))
    out.append("\n## 全部匹配正则\n\n")
    out.append("把这张表连同 `corpora/` 一起看，能回答「为什么这句没抽出来」。\n\n")
    for rule in ordered:
        out.append("### `%s` → `%s`\n\n" % (rule.name, rule.key_template))
        out.append("- trigger: `%s`\n" % _escape(rule.trigger))
        out.append("- value: `%s`\n" % _escape(rule.value_pattern))
        if rule.value_join:
            out.append("- value_join: `%r`\n" % rule.value_join)
        out.append("- max_value: %d\n\n" % rule.max_value)
    return "".join(out)


def main(argv):
    text = render()
    check = "--check" in argv
    if check:
        if not os.path.exists(TARGET):
            print("缺失 %s，先运行 python tools/gen_rules_doc.py" % TARGET)
            return 1
        with io.open(TARGET, encoding="utf-8") as handle:
            existing = handle.read()
        if existing != text:
            print("docs/reference/rules.md 与规则表不一致，请重新生成")
            return 1
        print("rules.md 与规则表一致（%d 条规则）" % len(RULES))
        return 0
    os.makedirs(os.path.dirname(TARGET), exist_ok=True)
    with io.open(TARGET, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
    print("已写入 %s（%d 条规则）" % (TARGET, len(RULES)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
