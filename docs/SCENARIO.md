# 社区多语公告的分语种可读稿的操作演示

在工程根目录对新库运行 `python3 -m service --db state/demo.sqlite3 demo`。输出逐步列出结构化响应。使用 `python3 -m service actions` 获取其余操作，`balance-newsletter-editions` 是一个可单独调用的业务入口。按下表准备前置状态后，再执行该动作。

| 步骤 | 动作 | 核对字段或状态 |
| --- | --- | --- |
| 1 | `stage-community-news` | `accepted` |
| 2 | `publish-newsletter-input` | `version` |
| 3 | `record-translation-clearance` | `event` |
| 4 | `balance-newsletter-editions` | `status`、`version` |
| 5 | `open-newsletter-layout` | `state`、`sequence` |
| 6 | `record-translation-clearance` | `event` |
| 7 | `recheck-proposal` | `validity` |
| 8 | `review-newsletter-layout` | HTTP 409 |
| 9 | `balance-newsletter-editions` | `status` |
| 10 | `record-translation-clearance` | `event` |
| 11 | `balance-newsletter-editions` | `status` |
| 12 | `open-newsletter-layout` | `state` |
| 13 | `review-newsletter-layout` | `state`、`sequence` |
| 14 | `review-newsletter-layout` | `state`、`sequence` |

## 书摊订印发刊演示

对新库运行 `python3 -m service --db state/bookstand.sqlite3 bookstand-demo`。六户中三户为英/西/索三语，其余为单语或双语兼读户；交通稿出英文+西语两栏，服务稿出英文+索马里语两栏。

| 阶段 | 动作 | 核对字段或状态 |
| --- | --- | --- |
| 来源 | `stage-community-news` / `publish-newsletter-input` | `accepted`、`version` |
| 定版定印 | `plan-bookstand-printing` | `purchase_guarantee=2`、`sets_printed=4`，每版买断 1、寄售 2 |
| 晚到名册 | `record-bookstand-roster` × 6 | 每户一条实名语言记录 |
| 名册核对 | `inspect-bookstand-roster` | `recorded=6` |
| 照签开印 | `open-bookstand-fulfilment` | `state=open`、`households=6` |
| 并发领刊 | `claim-bookstand-copy` × 3（三语户） | 每户两版各领一份，先买断后寄售 |
| 回读实领 | `inspect-bookstand-fulfilment` | 两版买断、寄售均 `sold_out=true` |

领刊动作支持 `Idempotency-Key`/`--request-id` 重试；十六路并发下同一键只发一次。
