# 扩展规则表：怎么加一条安全的抽取规则

规则表是记忆质量的瓶颈。这份指南讲清楚"怎么加"和"怎么不加"。

## 一条规则长什么样

```python
Rule(
    name="deploy.window",              # 规则名，会进 claim.note
    key_template="deploy.window",      # 抽出来的 claim key
    category="deploy",                 # 分类，用于领域开关
    trigger=r"(部署|发布|上线|发版)",    # 句子必须匹配它
    value_pattern=r"(?:只在|安排在)\s*(周[一二三四五六日天])",  # 第 1 组是值
    confidence=0.8,                    # 置信度
    priority=3,                        # 冲突时的优先级（小的赢）
    max_value=20,                      # 值最大长度
)
```

`match()` 的流程：

```
1. trigger 不匹配 → 返回 None（这条规则不适用）
2. value_pattern 不匹配 → 返回 None
3. 取第 1 组（或用 value_join 拼多组）
4. trim_value：去首尾标点、去语气词、截断
5. 过滤：空 / 停用词 / 含句读 / 纯动词 / 半截短语
6. 返回 RuleHit
```

## 加规则的三步

### 第一步：先写失败用例

在 `configs/eval-cases.json` 里加一条：

```json
{
  "name": "my-new-rule",
  "scope": "eval/subject-mine",
  "notes": "为什么要加这条：用户说'X 改成 Y'时抽不出",
  "turns": [{"text": "数据库从 MySQL 换成 PostgreSQL"}],
  "expect_claims": [{"key": "stack.database", "value": "postgresql"}]
}
```

跑一遍确认它是红的：

```bash
python -m memlane eval --cases configs/eval-cases.json
```

**这一步不能跳。** 不先写用例就加规则，等于闭着眼睛改代码。

### 第二步：加规则并验证

```python
Rule("stack.db", "stack.database", "stack",
     trigger=(r"(用|使用|换成|换回|改回|改成|迁到|迁移到|还是用)\s*"
              r"(MySQL|PostgreSQL|SQLite|Oracle|MongoDB|Redis)"),
     value_pattern=r"(MySQL|PostgreSQL|SQLite|Oracle|MongoDB|Redis)",
     confidence=0.86, priority=3, max_value=16),
```

```bash
# 单点验证
python -c "
from memlane.compiler.extract import Extractor
from memlane.contract.scope import Scope
for i in Extractor().preview(Scope.parse('t/s'), '数据库从 MySQL 换成 PostgreSQL'):
    print(i['key'], '=', repr(i['value']))
"

# 全量回归（关键）
python -m memlane eval --cases configs/eval-cases.json
python -m unittest discover -s tests -q
```

**两个都要跑**。eval 测的是"新句子能抽出来"，
unit test 测的是"旧句子没被搞坏"。

### 第三步：加单测锁住

在 `tests/test_compiler.py` 里加一个类：

```python
class TestMyNewRule(unittest.TestCase):
    def setUp(self):
        self.ex = Extractor()
        self.sc = Scope.parse("t/s")

    def _claims(self, text):
        return {c["key"]: c["value"]
                for c in self.ex.preview(self.sc, text)}

    def test_positive(self):
        self.assertEqual(self._claims("换成 PostgreSQL")["stack.database"],
                         "postgresql")

    def test_negative(self):
        """不该抽的场景也要测"""
        got = self._claims("今天天气不错")
        self.assertNotIn("stack.database", got)
```

**正例和反例都要写。** 只写正例的规则，迟早会把不该抽的句子也抽了。

## 值提取的四个陷阱

### 陷阱 1：可选捕获组返回 None

```python
value_pattern=r"(?:用|要)(更)?(简洁)"
```

`(更)?` 没匹配时 `group(1)` 返回 `None`，接着 `trim_value(None)` 崩。

**解法**：`Rule.match()` 已经处理了（fallback 到第一个非 None 组），
但你写规则时还是应该避免"第 1 组可选"。

### 陷阱 2：贪婪匹配跨分句

```python
value_pattern=r"([^\s]{2,20})"     # ❌ 会吃到逗号后面
value_pattern=r"([^\s，。]{2,20})"  # ✅ 排除标点
```

`match()` 有一层 `_BAD_VALUE_CHARS` 兜底，但兜底是"丢弃"，
丢弃意味着这条规则白写了。

### 陷阱 3：值里包含语气词/时态助词

`"别整英文了"` → `constraint.avoid = "整英文了"`

这个值永远检索不到（用户不会说"我想查整英文了"）。
`_looks_like_phrase()` 会过滤掉这类（以动词开头 / 以"了着过"结尾）。

**但更好的解法是收窄 value_pattern**，让它一开始就抽不出东西。

### 陷阱 4：多组拼接

有些值天然是两段：`"Python 3.11"`。

```python
value_pattern=r"(Python|Node|JDK)\s*(v?\d+(?:\.\d+){0,2})",
value_join=" ",     # ← 拼成 "Python 3.11"
```

不加 `value_join` 只取第 1 组，得到 `"Python"`，版本号丢了。
这个 bug 踩过（见 ADR-014 附近的说明）。

## 什么时候不该加规则

### 情况 1：只有一两次出现

规则是要长期维护的。为了一个只出现一次的句式加规则，
维护成本远大于收益。让用户 `set` 一下就行。

**判据**：这个句式未来一个月会出现 10 次以上吗？不会就不要加。

### 情况 2：值和 key 的对应关系不确定

"那个玩意儿换成新版本了" —— 抽成 `stack.framework` 还是
`tool.version`？不确定就不要抽。

抽错的代价（错误事实被长期采信）远大于漏抽（回落到原文）。

### 情况 3：需要跨句推理

"我们不用 MySQL 了" + "改用 PG" → 两条独立句子，

跨句推理是 LLM 的活，规则做不了。规则表只处理"一句话里
能确定事实"的情况。

## 规则的优先级怎么定

`priority` 数字小的赢。当前约定：

| 优先级 | 用途 |
| --- | --- |
| 2-3 | 高置信、明确的事实（DB 选型、语言偏好、邮箱） |
| 4-5 | 一般偏好与约束 |
| 6-8 | 风格、流程、团队类 |
| 9-12 | 模糊的"我们用 X"类 |

同一句里多条规则命中时，**不是只取最高优先级**，而是全部保留
（因为一句话里真的可能有多个事实）。优先级只影响同一 key 的冲突。

## 归一化放在哪里

**不要把归一逻辑写进 value_pattern。** 规则只负责"抠出原始文本"，
归一化统一在 `compiler/resolve.py` 的 `canonical_value()` 里做。

理由：

- 同一种归一（比如"周四 → thursday"）被多条规则用到
- 归一逻辑要单独测（`TestCanonicalValue` 有 34 个用例）
- 归一后的值要进 `_ALIAS` 反向表，供检索用

现有归一表：

| 表 | 覆盖 |
| --- | --- |
| `_DAY_WORDS` | 周一~周日、星期、礼拜 |
| `_DB_WORDS` | pg / postgres / mysql / sqlite... |
| `_BOOL_WORDS` | on/off/开启/关闭/是/否 |
| `_LANG_WORDS` | 中文→zh、英文→en... |
| `_TZ_WORDS` | 北京时间→Asia/Shanghai |
| `_CHANNEL_WORDS` | 企业微信→wecom |
| `_GENERIC_SYNONYMS` | ts→typescript、golang→go |

加新的归一：在对应表里加一项，然后在 `canonical_value` 里
加一条分支（或者复用现有的循环）。

## 完整的改动清单

加一条规则要碰的文件：

```
1. memlane/compiler/rules.py          加 Rule(...)
2. memlane/compiler/resolve.py        加归一（如果需要）
3. configs/eval-cases.json            加评测用例
4. tests/test_compiler.py             加正例 + 反例单测
5. docs/reference/rules.md            更新规则表文档
6. python tools/check_deps.py         确认没引入依赖
7. python -m memlane eval             全绿
8. python -m unittest discover        全绿
```

第 5 到 8 步都跑一遍，一次提交。

## 一个反面教材

早期为了"提高覆盖率"，一次性加了 12 条低置信度规则
（confidence 0.5-0.6）。结果：

- 覆盖率从 62% 提到 78%
- **准确率从 96% 掉到 81%**
- `config.port` 开始把日期里的数字当端口
- `entity.name` 把"项目叫怎么办"抽成名字

最后全部回滚。结论：**覆盖率是虚指标，准确率才是真的。**
一个抽错的 claim 会污染之后所有会话，而漏抽只是"没记下来"。

## 相关

- `memlane/compiler/rules.py` 的注释记着每条规则的踩坑来源
- `docs/adr/002-rules-not-llm.md` 讲为什么用规则
- `docs/adr/014-negation-scope-rule.md` 讲否定判定的坑
- `configs/eval-cases.json` 是回归保护
