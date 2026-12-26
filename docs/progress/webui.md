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

下一步为 UI2 的共享模拟路由和单目标终端。UI3 可消费固件工具 `siant-fw check` 的 schema_version=1 资源与能力输出，服务只允许引用登记目标。尚未接入真实 Host、路由板、串口、固件工具或烧录器。
