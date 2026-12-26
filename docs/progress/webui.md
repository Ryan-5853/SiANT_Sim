# WebUI 开发记录

## 运行与复现

在仓库根目录运行。管理服务与测试均独立于 CMake、固件和硬件。Linux 已验证 Node.js 24.24.0、npm 11.21.3、Chromium 147.0.7727.15。运行依赖 ws 8.23.3，浏览器测试依赖 Playwright 1.59.1，版本固定在 [package-lock.json](../../apps/manager/package-lock.json)。静态网页无需打包或公网 CDN。

```sh
npm ci --prefix apps/manager --offline --ignore-scripts --no-audit --no-fund
npm test --prefix apps/manager
node apps/manager/server.mjs --port 8787
```

上述离线安装使用已有 npm 缓存和 Playwright Chromium。如在空缓存的机器运行，在允许下载依赖时去掉 `--offline`，再运行 `apps/manager/node_modules/.bin/playwright install chromium`。只需启动服务时可对 `npm ci` 加 `--omit=dev`，无需浏览器测试依赖。

本机访问 [模拟管理台](http://127.0.0.1:8787/)。从另一台电脑查看时可用 `ssh -N -L 127.0.0.1:8787:127.0.0.1:8787 user@server`，如本地端口占用就换第一个端口。服务硬编码监听 127.0.0.1，拒绝非本机 Host、非同源写操作及非同源 WebSocket。只适用于可信单用户主机，未提供局域网身份认证。测试每次独立启动随机回环端口，结束时关闭。浏览器截图生成在 `tests/webui/test-results/`，不纳入 Git。

## UI1 · 四板五节点

- 集群 LAB-01 全部为合成观测。B01 有两个槽位，另三板各一颗。按整板和节点合并选中集合，基于稳定目标 ID 去重。支持搜索、状态筛选、版本差异、单颗详情、按需刷新和原始字段查询。MCU 03 仅保留历史 REPORT，串口用途未知，禁止自动探测。MCU 04 显示模拟故障。温度、缺失的运行版本如实留空。
- `GET /api/v1/snapshot` 返回一致的清单与游标。`GET /api/v1/targets/{id}` 返回详情，`POST /api/v1/targets/{id}/refresh` 需要同源 JSON、`mode=mock` 和 `inventory_revision`。管理时间为 Unix 毫秒。MCU 无同步时钟，页面按管理服务接收时刻计龄，来源与有效期逐字段记录。两秒一次的模拟 Host 更新不代表目标系统推理时长。
- `WebSocket /api/v1/events?service_id=…&cursor=…` 在当前服务实例内按十进制游标补发，最近 128 条事件之外发出 `gap`。浏览器保留断线前数据。游标缺失或实例变化时重新请求快照，重复与旧修订不覆盖新值。
- [ISA 解码器](../../apps/manager/isa.mjs) 仅解释 v0.1 单条成功 REPORT。`decodeReport(bytes, expectedEndpoint)` 读取 52 B 应答，校验 CRC、帧头、结果、两池容量和运行代，返回 `state`、`current_epoch`、`next_seq`、`axi_bytes` 和 `dtcm_bytes`。REPORT 不提供身份、固件版本或空闲容量。固定向量由 Python struct 与 zlib 独立计算。
- Linux 首轮 `npm test` 10 项通过、0 失败、0 跳过。含 Chromium 桌面 1440×960、手机 390×844、320 px 宽度检查、短断线补发及服务变更重取快照，截图为 `desktop.png` 和 `mobile.png`。

UI1 的一次独立集成复测在浏览器阶段停滞。随后改为先关闭 Chromium，再关闭管理服务及未完成的预连接，限制启动、单例测试和清理时间。Linux 连续三轮均为 10/10，各约 5.2 秒。

## UI2 · MockRouter 共享串口

| 目标 | 观测与调试能力 | 验证入口 |
|---|---|---|
| MCU 00 · sim-a | Host 模拟运行任务，另有独立控制台 | 观察 GEMV 进度。其他 MCU 持有调试通道时仍应更新 |
| MCU 01 · sim-b | Host 模拟就绪，独立控制台回显 | 点“通信终端”并申请独占。输入文本或 HEX，选择行尾，查看 TX / RX。另一页无法发送、释放或查看第一页面的日志 |
| MCU 02 · sim-c | 已登记的只读 SiANT 命令口 | 释放前一会话，选择此 MCU 并重新申请。只开放 REPORT，显示帧、CRC、epoch、序号和容量。空闲时每 6 秒由服务轮询，超过 18 秒即标为过期 |
| MCU 03 · sim-d | 历史 REPORT，串口角色未知 | 检查过期时间、未知运行固件和禁止探测原因 |
| MCU 04 · sim-e | Host 报告 HAZARD 并持有命令口 | 可查询 Host 状态，禁止控制台写入和独立分配命令序号 |

- 单进程内一个共享路由组，模拟适配器仅支持 UART。选路、回读、UID 与板型核对、收发和释放都经同一仲裁器。选路超时、无回读、错误目标、外部切换、映射改变或断开失败时隔离整组。故障注入和恢复仅在离线测试中执行，网页没有强制抢占入口。
- `GET /api/v1/routers` 和快照返回占用与轮询状态。`POST /api/v1/sessions` 传入 `mode=mock`、清单版本 `inventory_revision`、`target_id`、`role` 和 `queue=false`，已占用时返回 409。仅本次申请获得随机持有者凭据，后续操作通过 Bearer 请求头和请求体中的 `session_id`、`target_id`、`generation`、模式与清单版本核对。
- `POST /api/v1/sessions/{id}/messages` 还须包含唯一 `client_message_id`、`format`、`length`。独立控制台接受 `text` 或 `hex` 格式的 1–512 B 数据，原始字节统一以 `hex` 字段传递。只读探测用 `format=report`、`length=52`，帧由服务构造。相同消息与 ID 只发送一次，复用 ID 改变字节会被拒绝。单会话至多 1,024 个消息 ID。
- `POST /api/v1/sessions/{id}/renew` 续租，`DELETE /api/v1/sessions/{id}` 释放。标签页不保存凭据。关闭终端时主动释放，整页刷新或浏览器消失后旧会话至多保留约 20 秒。重新打开需主动申请。短暂断线时原页面核对服务实例和租约后可续订，未确认发送永不自动重发。
- 在已连接的事件 WebSocket 内发送 `action=subscribe`、持有者 `token`、会话 ID、目标 ID、代次和最后确认帧号 `after`，只向授权订阅者发送对应日志。最近 64 帧存在会话内存，缓冲覆盖时报告缺失范围。调试字节不进入公共事件流。用户可在当前页面主动导出本次日志。未发送草稿按目标隔离，离开页面后不保留。
- 所有串口数据均来自同步模拟回显或模拟 REPORT。没有打开设备文件、执行主机命令、连接探针或加载真实下载器。服务无跨进程硬件锁，不可直接作为真实硬件后端。UI3 尚未开始。

Linux 第一次终端浏览器测试未能创建第二个标签页，改用显式的 Playwright 上下文后通过。UI2 最终 `npm test` 共 23 项通过、0 失败、0 跳过。覆盖两个客户端同时申请、三页共享一次轮询、断线补发不重发、旧代次与异步尾帧隔离、过期禁写、身份与路由异常、消息去重、日志缺口和导出。另生成 `terminal.png`、`terminal-mobile.png` 两张实际视口截图。

## 下一步

UI3 按与固件线约定的 `siant-fw check` JSON `schema_version=1` 使用已登记的目标、板型、能力和资源。`capabilities.status=planned` 仅代表规划，`linked` 仅代表链接，不能据此推断部署成功。首先用模拟执行器实现冻结预检、幂等、互斥、取消和恢复。真实 Host、独立遥测、硬件调试与烧录均未验证。
