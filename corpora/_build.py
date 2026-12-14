"""Generate the corpora/ JSONL fixtures from the inline tables below.

Run: python corpora/_build.py

The corpora are used by ``tests/test_corpora.py`` to assert that the rule
table extracts the expected key from realistic sentences, and that it
deliberately extracts nothing from the trap sentences.

``expect: null`` means "this sentence must produce zero claims". Every entry
with a non-null expectation is a positive contract; every null is a negative
one. The negative cases are the more valuable half -- a false claim is worse
than a missed one.

Several expectations carry an inline note explaining *why* the engine produces
two claims from one sentence. Those notes record decisions that looked like
bugs and turned out to be the right behaviour, so think before "fixing" an
expectation just to make a test go green.
"""

import io
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))

CORPORA = {
    "chinese-prefs.jsonl": [
        # 前置说法和后置说法都要接住。同句后半段「别整英文了」判为否定，
        # 另落 pref.language.avoid.code=en。
        ("以后都用中文跟我说话，别整英文了。", "pref.language.code", "zh"),
        ("我更喜欢简洁的回答方式，别一次给我两千字。", "pref.style.rule", "简洁"),
        ("回复不要超过三段。", "constraint.avoid", "超过三段"),
        ("时间一律显示成北京时间。", "pref.timezone", "Asia/Shanghai"),
        ("以后有事直接发我企业微信。", "pref.channel", "wecom"),
        # 条件式通知偏好，不是"不要推送"，故不抽 avoid。
        ("我不想收到每日推送，只在失败时才通知我。", None, None),
    ],
    "stack-decisions.jsonl": [
        ("这个服务后端统一用 PostgreSQL 吧。", "stack.database", "postgresql"),
        ("我们决定还是换回 MySQL，运维熟。", "stack.database", "mysql"),
        # 迁移句同时产生 stack.database 与 stack.migration。
        ("数据库从 MySQL 迁到 PostgreSQL 了。", "stack.database", "postgresql"),
        ("主语言用 Go，因为要跑在边缘设备上。", "stack.language", "go"),
        # 跨分句两条独立事实：用什么 / 别用什么，不能折叠。
        ("Web 层基于 FastAPI，别再上 Django。", "stack.framework", "fastapi"),
        ("Node 那边用的是 18。", "stack.runtime.version", "node 18"),
        ("端口定了 8080。", "config.port", "8080"),
    ],
    "deploy-windows.jsonl": [
        # 同分句列举收敛成最后一项 -> thursday。
        ("部署只能安排在周二或周四。", "deploy.window", "thursday"),
        # 否定词在前、否定词在后，两种语序各一例。
        ("别在周五发版，出了事没人管。", "deploy.forbidden_day", "friday"),
        ("发版时间改到周四下午。", "deploy.window", "thursday"),
        ("周末和节假日一律不许上线。", "deploy.forbidden_day", "weekend"),
    ],
    "negation-traps.jsonl": [
        # 「X 起就 Y」是陈述既成事实，不是禁止令。版本号是真实事实要抽，
        # 但整句不能被判成否定而改写成 avoid 键。
        ("Go 1.22 起就不用循环变量了。", "stack.runtime.version", "go 1.22"),
        ("Rust 从 2021 起就不用 extern crate 了。", None, None),
        # 否定句要落 avoid 键，值必须可检索，不能是「再用」这类半句。
        ("以后别再用 MySQL 了。", "stack.avoid.database", "mysql"),
        ("不要用 SQLite 存生产数据。", "stack.avoid.database", "sqlite"),
        ("我们不再用 Oracle 了。", "stack.avoid.database", "oracle"),
    ],
    "workflow-team.jsonl": [
        # 含空格的短语值不能被截断。
        ("提交信息统一用 Conventional Commits。", "workflow.commit.format", "conventional commits"),
        # 尾部修饰语要截掉。
        ("分支命名用 feature/xxx 这种格式。", "workflow.branch", "feature/xxx"),
        ("测试必须要覆盖边界条件。", "workflow.test", "覆盖边界条件"),
        ("项目负责人是 alice。", "team.owner", "alice"),
        ("团队统一用 PyCharm，别装别的。", "tool.editor", "pycharm"),
        ("shell 用 zsh。", "tool.shell", "zsh"),
    ],
    "edge-cases.jsonl": [
        ("", None, None),
        ("。。。", None, None),
        ("a", None, None),
        ("我的邮箱是 bob@example.com。", "contact.email", "bob@example.com"),
        ("这个项目叫 memlane。", "entity.name", "memlane"),
        ("别。", None, None),
        # 同分句「别用中文」+「用英文」收敛到最后一项，且判为否定。
        ("以后都别用中文，用英文。", "pref.language.avoid.code", "en"),
    ],
}


def build():
    for filename, rows in CORPORA.items():
        path = os.path.join(HERE, filename)
        with io.open(path, "w", encoding="utf-8", newline="\n") as handle:
            for text, key, value in rows:
                record = {"text": text}
                if key is None:
                    record["expect"] = None
                else:
                    record["expect"] = {"key": key, "value": value}
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        print("%-28s %3d lines" % (filename, len(rows)))


if __name__ == "__main__":
    build()
