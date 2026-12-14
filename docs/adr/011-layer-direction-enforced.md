# ADR-011：分层依赖方向单一，用工具强制

- **状态**：已接受
- **日期**：2026-12-14
- **影响面**：全局，`tools/check_layers.py` 强制执行

## 背景

项目有 47 个模块。这类规模的项目，如果不显式定依赖方向，
三个月后一定会出现 `contract` 反过来 import `runtime` 的情况。

而那种情况一旦发生，症状是：**导入一个"纯数据类"要 200 毫秒**，
因为它顺带把 SQLite 连接、账本、提取器全加载了。
更糟的是测试：测一个纯函数要先建临时数据库。

## 决策

**八层，依赖只能向上。用 `tools/check_layers.py` 扫 AST 强制。**

```
rank 0   contract   纯数据与纯函数，零 IO
rank 1   store      SQLite 落盘
rank 2   ledger     账本与链校验
rank 2   compiler   文本 → 事实
rank 3   evals      自检与评测
rank 3   runtime    编排：写、读、会话、GC
rank 4   bridges    对外适配：MCP / HTTP
rank 5   cli         命令行
```

规则：`src.rank >= dst.rank` 才允许。
反向（`src.rank < dst.rank`）一律违规，除了白名单里的少数例外。

## 为什么 evals 是 rank 3 而不是 rank 6

自检层要"看穿"所有层才能验证它们，所以直觉上应该在最上面。
但把它放太高会让 `runtime → evals` 变得"合法"，
而那个方向是必须禁止的（生产路径不能依赖自检代码）。

所以 evals 定在 rank 3（和 runtime 同级），
并且在 `FORBIDDEN` 里显式禁止 `runtime → evals`。

配套解决：`Engine.doctor()` 不 import evals，
而是通过 `DOCTOR_REGISTRY` **注册回调**：

```python
# runtime/engine.py
DOCTOR_REGISTRY: List[Any] = []

def doctor(self):
    if not DOCTOR_REGISTRY:
        raise MemlaneError("自检层未注册", hint="import memlane.evals.checks")
    out = []
    for fn in DOCTOR_REGISTRY:
        out.extend(fn(self))
    return out

# evals/checks.py（模块末尾）
from ..runtime.engine import DOCTOR_REGISTRY
register_into(DOCTOR_REGISTRY)
```

这样依赖方向是 `evals → runtime`（正确），
而功能上是 `engine.doctor()` 调自检（也是用户想要的）。

## 明确禁止的方向

除了 rank 比较，还有几条"rank 合法但逻辑上不该有"的：

| 方向 | 为什么禁止 |
| --- | --- |
| `runtime → evals` | 生产路径不得依赖自检层，否则自检本身成了被测对象 |
| `store → compiler` | 存储层不该知道提炼规则，否则换规则就要改表结构 |
| `contract → store` | 契约层零 IO |
| `contract → runtime` | 契约层零 IO |
| `store → runtime` | 存储是被编排的一方，不反过来调编排 |
| `ledger → runtime` | 同上 |

## 工具怎么实现的（以及踩过的坑）

第一版只扫绝对导入（`from memlane.x import y`），
结果依赖矩阵全是 0 —— 因为项目内部**几乎全用相对导入**
（`from ..contract.claim import ClaimKey`）。

检测器自己静默失效，比没有检测器更危险：它会给出一份
"全部合规"的假报告。

现在同时处理两种写法，并把相对导入的 `level` 还原成绝对路径：

```python
if node.level:                       # 相对导入
    pkg = ["memlane", src_layer]
    up = node.level - 1
    base = pkg[:len(pkg) - up] if up else pkg
    if node.module:
        base += node.module.split(".")
    target = target_layer(".".join(base))
```

第二版判定方向还写反了（把"高层调低层"当违规），
矩阵一出来就发现 94 处"违规"，全是正常的。
现在的判据写在注释里：`依赖只能向上 = src_rank >= dst_rank`。

## 代价

- **每次加模块要想清楚归哪层**。想不清楚通常意味着模块职责不清
- **跨层复用要绕**。比如 `writer` 想用 `reader` 的某个函数，
  就得把那个函数下沉到 `store` 或 `contract`
- **工具是自制的**。没有 mypy 插件那种成熟度，
  但胜在简单可读，报错信息直接说"哪一行、哪个方向、为什么不对"

## 一个真实收益

`check_layers` 抓到的第一处违规就是 `runtime → evals`。
当时 `doctor()` 里写着 `from ..evals.checks import run_doctor`
（延迟导入，但 AST 照样算依赖）。

如果没有这个工具，这条依赖会一直在。它的后果是：
生产包必须带上 `evals/`（约 520 行），而且自检里任何异常
都可能影响正常写入路径 —— 因为它们在同一个 import 图里。

改成注册制之后，`import memlane` 不再加载 evals，
`python -c "import memlane"` 从 180ms 降到 95ms。

## 相关

- `tools/check_layers.py`（可 `--graph` 看依赖矩阵）
- `memlane/runtime/engine.py` 的 `DOCTOR_REGISTRY`
- `memlane/evals/checks.py` 末尾的 `register_into`
- `tests/test_runtime.py::TestDoctorInjection` 钉死了这个约束
