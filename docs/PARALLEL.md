# 并行开发与合并

以 `design-v0.1` 保存 11 份原始文档。三个开发分支从共同基线开始，分别使用 Linux Git worktree。主工作树保留 `main`，由协调者完成接口复核、合并、独立回归与交接。运行 `git worktree list` 查看实际路径。

| 分支 | 负责范围 | 首轮验收 | 工作记录 |
|---|---|---|---|
| dev/sim | CMakeLists.txt、include/siant、src、apps/simulator、configs/hardware、configs/experiments、tests/simulator | P1 固定 FILL、故障与确定性回放，Debug 和 Release | docs/progress/sim.md |
| dev/firmware | tools/firmware、firmware、configs/boards、configs/firmware、configs/targets、tests/firmware | FW1 合成板型、资源冲突和能力清单，随后 FW2 离线交叉编译 | docs/progress/firmware.md |
| dev/webui | apps/webui、apps/manager、tests/webui | UI1 模拟总览及断线恢复，UI2 MockRouter 仲裁和隔离 | docs/progress/webui.md |

## 交付顺序

1. 每条线先读 AGENTS.md、README 的 D1–D7 和交接单。只在自己的 worktree 内编写、构建、测试和提交。按需建目录。编译产物与依赖保留在各自工作树的忽略目录。提交前查 `git status --short` 和 `git diff --cached --check`。不跨树清理，不向外部推送。
2. ISA、STM32H723、仿真手册和调试路由接口共同约束各线。P1 以 ISA §7.1 固定字节及计时验收。FW1 提供版本化、可独立校验的板型资源与能力数据。UI1 使用明确标记的模拟状态。协议、公共配置或接口如需调整，先把冲突和可复算样例交协调者核定。
3. 交付可测试的提交。记录实际输入、命令、通过与失败数、未验证项和下一步。公共 README、HANDOFF、DEVELOPMENT 和集成测试由协调者在主线统一更新。合并前审阅差异并在 Linux 复测，合并后在独立构建目录执行集成验收。已合并的分支在下一轮开始前同步主线。
4. 仅做离线实验和模拟路由。Web 服务绑定回环地址。交叉编译不触发烧录。没有实际板型、接线和明确的部署授权时，不访问实机、探针或串口。
