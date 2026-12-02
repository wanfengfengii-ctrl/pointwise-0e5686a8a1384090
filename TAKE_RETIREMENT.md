# 实读撤用与签单办理

录音台保存固定校样、实际朗读及录音批。签交台办理待签单和交件。两台分别保存自己的库，通过 HTTP 交接。一张待签单备妥后固定整份校样及逐项采用的实读任次和出处。即使录音台停机，签交台也可以决定签发或取消该单。

## 办理请求

沿用原服务的 JSON 请求方式。`batch_id`、`draft_id`、`request_id` 是非空字符串，`proof_id` 和 `take_id` 是正整数。

| 所在端 | 请求 | 字段 |
|---|---|---|
| 录音台 | `POST /controlled-batches` | `batch_id`、`proof_id` |
| 签交台 | `POST /controlled-handoffs` | `draft_id`、`batch_id` |
| 签交台 | `POST /controlled-handoff-actions` | `request_id`、`draft_id`、`action`，其中 `action` 为 `issue` 或 `cancel` |
| 录音台 | `POST /take-retirements` | `request_id`、`batch_id`、`take_id` |
| 录音台 | `POST /draft-outcomes` | `request_id`、`draft_id`、`batch_id`、`outcome`（`issued` 或 `cancelled`） |

受控批在首读前建立并固定校样。同号同校样可复领建立结果，已开始的普通批或换校样请求返回 409。实读和补读确认沿用原入口与核对规则。录音台的 `GET /progress?batch_id=...` 对受控批保留原核对结果，另在 `takes` 中列出所有实读原记录和各自的 `retirement_status`。状态使用 `active`、`pending` 或 `retired`。撤用保留原首读、原文字和原确认补读记录，后来的同文实读仍以自己的任次和原核对资格办理。

`/draft-outcomes` 只用于把签交台已经成立的签发或取消结局补送到录音台。录音台也接受同参重投的签单办理，并在结清核对时向签交台查回已有结局。

备妥返回 `status` 为 `prepared`，列 `draft_id`、`batch_id`、`proof_id`、`items` 和 `receipt`。`items` 沿用普通交件的采用记录和校样项次序。依原核对尚欠合格实读时，按普通签交的欠项格式返回 409。已撤用的任次不能支持新备单，返回 409。涉及尚待核清撤用的任次时，新备单可返回 202。无涉签单照办。

一张备妥单只能首次签发或首次取消一次。签发返回原交件字段及 `draft_id`、`request_id`。在签交台沿 `GET /handoffs?handoff_id=...` 可领同一件。取消返回 `status` 为 `cancelled`，列 `draft_id`、`request_id` 和 `receipt`。已结单以新办理号请求签发或取消返回 409。

撤用须等该任次所有还可能首签的资格结清。录音台能确认尚未交出任何签用资格时，签交台停机也可办妥。待核返回 202 与 `status` 为 `pending`，列本端已知欠项。待核期间仍可兑现原已备妥的签单。结清依据抵达录音台后，录音台可在签交台停机时确认撤用。办妥返回 `status` 为 `retired`，列 `request_id`、`batch_id`、`take_id` 和 `receipt`。已撤用后，迟到的旧请求或交接材料不得为它产生新资格。录音台上的普通 `POST /handoffs` 对受控批返回 409。

成功写入返回 201。备单以 `draft_id` 判重，其他新增办理分别在各自入口按 `request_id` 判重。成功同号同参失答或重开后返回同一办理结果，复领原备妥结果不改变签单的当前结局。已绑定的号码换参、串批或业务冲突返回 409，未知引用返回 404，字段无效返回 400。等待核对的办理可原参续办。请让操作者在恢复连接后能通过重投原办理或另行办理回报，把已经成立的结局送达录音台，并说明对应的请求入口。

查单返回 200 与本端已知状态、已知欠项及已有原执。查询通过签交台的 `GET /controlled-handoffs?draft_id=...`、`GET /controlled-handoff-actions?request_id=...`，或录音台的 `GET /take-retirements?request_id=...`。查单不签发、不取消、不撤用，也不补办交接。

## 办理示例

录音台签只有一句「请戴好耳机」的校样，用返回的 `proof_id` 开受控批 B，沿 `/readings` 登记正确文字，记返回的 `take_id` 为 A1。签交台给 B 备妥 D1 和 D2，两单都应指向 A1。D2 写入后切掉回包。取消 D1 后，录音台申请撤 A1 应得 202。停录音台，签交台仍可首次签发 D2，交件的 `items[0].adopted_from.take_id` 等于 A1。

恢复录音台并交达 D2 的结局及相关依据，再停签交台。原参续办撤用应得 201，核对结果仍能找到 A1 原记录。重开签交台，同号原参重投 D2 的签发及备妥请求均领回各自原结果，D2 仍已签。旧交接材料迟到时不得另成新单，新的签单也不能用已撤的 A1。尚未交出资格的另一批实读可在签交台停机时撤用。同样文字在其他批的合格实读可以照常备单，其他批的实读号与 B 串用时返回 409。

## 启动与演练

`python3 -B -m source.service --db studio.sqlite3 --port 8765` 启动原业务。功能完成后，同一入口在 `STUDIO_ROLE` 为 `recording` 或 `signing` 时分别运行录音台或签交台，`STUDIO_PEER_URL` 提供另一台的环回 HTTP 地址。每台以自己的 `--db` 路径启动及重开。

`retirement_lab.py` 提供 `desks()` 和 `create_one_item(recording)`。`desks()` 启动两个进程并给每端一条重开后地址不变的环回转发通道。通过 `desk.relay.request(method, path, body)` 发送 JSON 请求，通过 `desk.stop()` 或 `desk.start()` 停机或重开。`desk.relay.drop_next_reply(method, path)` 等上游产生完整响应后截断应答，`dropped` 保留当次请求及上游实际响应，`replay_dropped()` 重投该请求。直接执行 `python3 -B retirement_lab.py` 会用两个普通服务进程验证夹具以及原交件的持久读回。

运行清单 `.pointwise-runtime.json` 使用现有 `version`、`kind`、`setup`、`start`、`readiness_path`、`verify` 和 `demo` 约定。完成功能后，核验入口应覆盖原回归和撤用办理，并在核验失败时返回非零退出码。演示入口应显示实际请求产生的办理结果。
