# AskData 评估报告

> 日期：2026-11-06
> 模型：`qwen3.5-omni-plus`
> 用例：40（SQL 36，追问/拒答 4）
> 检索：`hybrid`；语义层：`metrics.yml` v2；示例检索：开
> EX 定义：候选结果集与 gold 结果集按值多重集比较；浮点保留 2 位，忽略列名与列顺序。
> 投影：`answer_columns` 只比较答案对象列，`answer_index` 只比较指定列（如增长率）；额外证据列不惩罚。
> 注意：单次运行，temperature=0 但推理模型仍有随机性；评估集经过多轮口径修正，分数不代表未见问题上的泛化。

## 1. 总览

| 指标 | 结果 |
|---|---:|
| 路由准确率 | 100.0% |
| Valid SQL Rate | 100.0% |
| Execution Accuracy | 100.0% |
| 追问/拒答正确率 | 100.0% |
| 平均延迟 | 1437 ms |
| p95 延迟 | 2648 ms |
| Prompt tokens | 100926 |
| Completion tokens | 5321 |
| 总成本 | $0.0000 |
| 修复触发 | 5 例 |
| 修复成功率 | 100.0% |

## 2. 分难度

| 难度 | 用例 | Valid SQL | Execution Accuracy |
|---|---:|---:|---:|
| simple | 12 | 100.0% | 100.0% |
| moderate | 16 | 100.0% | 100.0% |
| challenging | 8 | 100.0% | 100.0% |

## 3. 失败案例

无。

## 4. 复现

```bash
python scripts/build_golden.py
python scripts/run_eval.py
```

逐例明细见 `data/eval_results.jsonl`，gold SQL 见 `data/golden.jsonl`。
