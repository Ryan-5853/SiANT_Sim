# STM32H723ZE 板卡工程与资源验证

这里交付的工程均在 Linux x86-64 上生成、交叉编译和复验。工程采用 **STM32H723ZET6、LQFP144 的实验配置**。板上晶振、外部电源连接、Flash 保留区、选项字节和外设布线均未确认。本页的镜像没有实板部署资格。工具不枚举探针、读 UID、打开串口或写 Flash。

## 先复核已有工程

在 Linux 仓库根目录运行。服务器已安装隔离的 CubeMX 和 H7 包。`doctor` 复核工具、器件库和已生成的工程，`verify` 在临时目录重新编译和启动模型。二者都不需要再次启动 CubeMX。

```sh
st="$PWD/out/st"
suite="$st/h723ze-suite-v3"
wheel="$PWD/out/unicorn/unicorn-2.1.4-cp37-abi3-manylinux_2_17_x86_64.manylinux2014_x86_64.whl"
tools/firmware/siant-fw doctor --vendor-root "$st" --input "$suite/boards/hal-tick-rx0"
audit=$(mktemp -d)
python3 -B tools/boards/board_suite.py verify --st-root "$st" --wheel "$wheel" --suite "$suite" --clocks "$audit/board-clocks.json"
sha256sum "$suite/acceptance.json" "$audit/board-clocks.json"
python3 -B tools/boards/pin_review.py --suite "$suite" --output "$audit/pins"
```

服务器这份 `acceptance.json` 的 SHA-256 为 `00ab31885fea6369e82582bf6a0c2703a7d3f3e5a22af581fa02cb41a3a7f58d`。其中 `projects` 按相对路径列出 8 个工程。每个工程的 `SiANT_H723ZE/` 是 CMake 源码目录，`arm-build/` 存放同名 ELF、BIN、HEX 和 MAP。另有三份模拟启动报告，分别位于 `commands/runtime_boot.json`、`ram/runtime_boot.json`、`ospi/resource-boot.json`。每个报告都保留 `hardware_verified=false` 和 `deployable=false`。

在 Linux 上查看八线配置，从 `$suite/ospi/ospi-rx0/SiANT_H723ZE/SiANT_H723ZE.ioc` 开始。两次生成得到的 16 份工程内配置均通过 `ProjectManager.CustomerFirmwarePackage=../../../../STM32Cube_FW_H7_V1.13.1` 指向同一套 H7 文件，按每个配置所在目录实际解析过。移动单个工程会改变这个相对关系。要调整引脚，请另建实验目录，避免覆盖总表绑定的文件。

| 套件内路径，N 为 0 或 2 | 功能 | BIN 字节数 | 已核对的边界 |
|---|---|---:|---|
| `boards/hal-tick-rxN` | ST 生成的 HAL 基础工程 | 16,748 | HAL 启动及外设初始化，含强 SysTick 中断处理程序 |
| `commands/hal-command-rxN` | HAL 初始化后接入命令运行时 | 23,032 | 支持 NOP、HALT、RESET、REPORT、COPY、FILL，系统 DTCM 余 11,936 B |
| `ram/hal-ram-rxN` | 开启串口之前执行 RAM 内部回环与 F32 GEMV | 35,060 | 36 B 输入、8 B 输出、3 次提交、1 次重放，结果 [9,10]，系统 DTCM 余 11,424 B |
| `ospi/ospi-rxN` | ST 生成的八线控制器资源工程 | 19,384 | 无命令运行时。另构建 43,492 B 临时镜像验证驱动绑定，禁止访问外部数据对端 |

每个目录的 N 表示同一实验板的 DMA1 RX Stream 变体。项目仍使用节点 0，TX 固定 Stream 1。八个工程不代表八块已接线的 MCU。

### 当前版本与历史记录

第三套工程由 `a85ed06` 的板级源码构建，时钟复核存放在 `runs/lab-h723-v3/verify-clocks.json`。用同一份工程再次执行 `verify` 会核对每份原始记录，以及从源码复建的 ELF、BIN、HEX、MAP。要在管理台查看，可在安装好[管理台依赖](../../README.md#模拟管理台)的 Linux 终端执行以下命令，页面显示的时钟均为标称值。

```sh
node apps/manager/server.mjs --port 8787 --cubemx-report "$suite" \
  --cubemx-clocks "$PWD/runs/lab-h723-v3/verify-clocks.json"
```

服务器保留 `h723ze-suite-v1`、`h723ze-suite-v2` 用于复现修复前的行为。两者从 Linux 空目录生成，32 份编译文件逐字节相等。两次生成的 `mx.log` 不相同，依赖该日志的证据哈希、命令报告、启动记录及验收总表也就不同。两份时钟数据只有绑定总表的 `acceptance_sha256` 不同。即便固件相同，服务仍应拒绝交叉搭配这两套工件与时钟记录。复建旧命令固件请在 `89faa13` 的独立源码副本运行。第三套修改了发送保护，使用新的程序身份。

### 使用完整固件包再次生成

完整固件包安装后，在同一深度的另一新目录 `out/st/h723ze-suite-v3-full` 从空目录重建，并单独执行 `verify`。与 `h723ze-suite-v3` 逐项比较，总计 8 份工程内 `.ioc`、32 份编译文件及 144 行引脚对照均逐字节相同。去除各自总表的摘要绑定后，10 个镜像的时钟记录也一致。

| 记录 | 第三套 | 完整包复建 |
|---|---|---|
| `acceptance.json` | `00ab31885fea6369e82582bf6a0c2703a7d3f3e5a22af581fa02cb41a3a7f58d` | `5ee06aa22d39040a347472cbb411404f83963ee66425e900f0b4cfe188d0cc61` |
| `verify-clocks.json` | `259025756a01248f44ecc6ab4f69e322e24a6e0e2099661954eb2f852648b49d` | `179aa5b7dc776c785180a1ac054949aaa30743ffae23fa0d07eada7ea8a457c6` |

不同的 `mx.log` 会改变 `cubemx-evidence.json` 的日志摘要，进而改变命令和 RAM 工程的四个报告摘要以及两份启动记录的摘要。这 6 个值是两份验收总表的差异。不能互换总表及其时钟文件。完整包复建的成对记录见 `runs/lab-h723-v3/complete/`，常用入口保留第三套及其原始绑定。

## 从空目录重建

已装好下表中的依赖后，执行一次 `generate` 即可完成四次隔离 CubeMX 生成、四个命令或自检派生工程、编译复建、M7 验证和总表生成。目标必须是新目录。所有输出和临时文件均在 Linux 侧，已有工程不会被覆盖。只对上面列出的固定输入和工具版本做过验证。

```sh
work=$(mktemp -d "$PWD/out/st/run.XXXXXXXX")
target="${work}-suite"
python3 -B tools/boards/board_suite.py generate --st-root "$st" --wheel "$wheel" \
  --suite "$target" --clocks "$work/first.json"
python3 -B tools/boards/board_suite.py verify --st-root "$st" --wheel "$wheel" \
  --suite "$target" --clocks "$work/recheck.json"
cmp "$work/first.json" "$work/recheck.json"
python3 -B tools/boards/pin_review.py --suite "$target" --output "$work/pins"
```

只需要一个基础工程时，可运行 `python3 -B tools/boards/cubemx_lab.py generate --rx-stream 2 --output "$work/single"`。单独派生命令工程用 `python3 -B tools/boards/cubemx_command.py --input "$work/single" --rx-stream 2 --output "$work/command"`。要创建 RAM 派生工程，给后者加 `--ram-selftest` 并换一个新输出目录。只检查两套 OSPI 资源可执行 `python3 -B tools/boards/cubemx_ospi.py inspect --projects "$suite/ospi"`。

### 版本和依赖

| 组件 | Linux 本地位置或版本 | 可复核依据 |
|---|---|---|
| 宿主 | Ubuntu 22.04.5 x86-64，Python 3.10.12，CMake 3.22.1，Ninja 1.10.1 | `tools/firmware/siant-fw doctor` 报告原生构建就绪状态。不启用厂商检查时不要求 CubeMX |
| Arm 工具链 | GNU Arm Embedded GCC 10.3.1，binutils 和 newlib-nano | 编译后调用 size、objcopy、objdump、nm 核对镜像和链接结果 |
| STM32CubeMX | `out/st/CubeMX-6.18.1/MX/STM32CubeMX`，配套 JRE 和 DB.6.0.181 | [ST 的 Linux 使用说明](https://dev.st.com/stm32cube-docs/stm32cubemx/6.18.1/en/docs/markup/CubeMX_UserManual/chapters/03_3_installing_and_running_stm32cubemx.html)，[官方 Linux 归档](https://sw-center.st.com/packs/resource/library/stm32cube_mx_v6181-lin.zip) |
| STM32CubeH7 | `out/st/STM32Cube_FW_H7_V1.13.1` | [ST 版本 1.13.1](https://github.com/STMicroelectronics/STM32CubeH7/tree/4a358b8aad71369e1af744ad54e28235c578882f)，[CMSIS Device H7](https://github.com/STMicroelectronics/cmsis-device-h7/tree/277b283ad9ab79ea85ee42920e371b019d7defb0)，[HAL](https://github.com/STMicroelectronics/stm32h7xx-hal-driver/tree/65e5c7e40456f4d76d79f972738a16cb3a17762c) |
| 交叉核对器件库 | `out/st/pin-data` | [ST 开放引脚数据](https://github.com/STMicroelectronics/STM32_open_pin_data/tree/7d1f1514ed5583ec5007ad91236b4e1d377295b1)，与 CubeMX 内置 MCU 和 GPIO XML 分别校验 |
| 隔离与处理器模型 | bubblewrap、xvfb-run、Xvfb、xauth、Unicorn 2.1.4 本地 wheel | [Unicorn ARM 模型定义](https://github.com/unicorn-engine/unicorn/blob/2.1.4/qemu/target/arm/cpu.c)，启动后实际查询模型并执行双精度转换 |

如需重建安装目录，先从 ST 取得符合其许可条件的 Linux 归档。`out/st/packages/cubemx-linux-6.18.1.zip` 应为 672,519,543 字节，SHA-256 为 `08c4cef5487cd7d36c1f1e6e0267396a4e2e17f6aace401229ed7ed0baf7841f`。将 H7、CMSIS、HAL 和引脚库按上表版本放入新根目录后，使用以下命令。仓库不打包厂商工具或下载凭据。

```sh
new=$(mktemp -d "$PWD/out/st-local.XXXXXXXX")
python3 -B tools/boards/cubemx_lab.py --st-root "$new" install --archive "$st/packages/cubemx-linux-6.18.1.zip"
```

此命令只展开 CubeMX 及其 JRE。新目录还需上述 H7 与引脚库。H7 官方 Git 仓库使用子模块，不能把缺少实际 `Drivers/CMSIS/Device/ST/STM32H7xx` 或 `Drivers/STM32H7xx_HAL_Driver` 内容的空目录当作完整包。`doctor --vendor-root` 会核查 190 个头文件、包描述、器件 XML 和交叉编译断言。显式 `--input` 只接受一份已知基础工程。生成条件以实际新建工程为准，程序不会查询账号登录状态。

### 完整的 H7 固件包

服务器的 `out/st/STM32Cube_FW_H7_V1.13.1` 来自上表的 ST Git 版本。针对固定提交核对了主仓库的 28,494 个文件及 51 个子模块的 3,704 个文件。最初生成工程时 HAL 和 CMSIS Device H7 的 572 个文件均已齐全。随后按主仓库记录的准确提交补齐另外 49 个模块，包含各评估板 BSP、组件及中间件。原有文件不变。完整包的 `doctor` 输出与补齐前逐字节相等。

本地 `out/st/packages/STM32CubeH7-1.13.1/` 下的 `verified.json` 记录了下载时各模块的提交、压缩包摘要、内容摘要及补齐前文件数。`files.sha256` 是安装完成后 32,198 个文件的清单。可直接核实本机内容。

```sh
pkg="$PWD/out/st/packages/STM32CubeH7-1.13.1"
printf '%s  %s\n' b68d9825a1a8af0f7f6b23b3d6cf8eeb9b831b2160b6435ae66564519b2bad56 "$pkg/files.sha256" | sha256sum -c -
(cd out/st/STM32Cube_FW_H7_V1.13.1 && sha256sum -c --quiet "$pkg/files.sha256")
```

## 芯片与链接结果

[ST DS13313 Rev 5 图 6](https://www.st.com/resource/en/datasheet/dm00701028.pdf#page=55)是从封装上方看到的引脚图。`pin_review.py` 按逆时针脚号独立核对 144 个位置，并将脚位 CSV 的摘要经工程报告关联到总表。先执行完整的 `board_suite.py verify`，再用脚位工具查询分配与差异。四份 CSV 均包含 114 个 I/O、27 个 Power、一个 Reset、一个 Boot 和一个 MonoIO。其中第 52、62、121、131 脚从原始图及引脚表核实为 VDD，各自前一脚为 VSS。基础版共 6 条信号，八线版另加 10 条。两者均保留 NRST，不能将未分配的 I/O 直接认作 PCB 空闲脚。

`runs/lab-h723-v3/pins/pin-review.csv` 同时列出脚号、引脚名称、CubeMX 完整名称、类型、基础及八线工程的信号和采用的复用编号。SHA-256 为 `40d7b0963fc522e31dcf8741a884ef3394a6e73ee2b8147def166b4d19b8a734`。`pin-review.json` 另含四条来源和验收总表摘要。USB、VCAP、VREF+ 等连接还需结合实际设计复核。

- 依据 [STM32H723 数据手册](https://www.st.com/resource/en/datasheet/stm32h723ze.pdf)和[芯片约束](../STM32H723.md)核对封装。固定实验采用 3.3 V、LDO、VOS0、25 MHz HSE，系统时钟 520 MHz、AHB 260 MHz，APB 130 MHz。频率是配置目标，晶振误差和硅版本待核实。
- USART3 为 PD8/PD9、AF7，120 MHz 内核时钟、3 Mbaud、8N1。RX 使用循环 DMA，TX 使用普通 DMA，优先级低。预留 PA13、PA14、NRST、PH0、PH1。引脚检查、DMA 请求、NVIC、PLL 和生成代码经两份器件库、68 个基础交叉编译断言及 88 项 HAL 条件核对。
- OCTOSPI1 走 OSPIM P1。IO0–3 使用 PD11、PD12、PE2、PD13 的 AF9，IO4–7 使用 PE7–PE10 的 AF10，PF10 AF9 为 CLK，PG6 AF10 为 NCS。D1HCLK 目标 260 MHz，分频 4，标称 65 MHz，无 DQS。MDMA 通道 0、请求号 22 对应 FIFO 阈值，轮询路径保持 OCTOSPI 和 MDMA 中断关闭。19 位地址仅为 8×64 KiB 实验窗口的资源约束，不能由时钟推断数据带宽或读写协议。
- 命令和 RAM 运行时将 AXI 池固定在 `0x24000000`，容量 256 KiB。DTCM 池始于 `0x20000000`，容量 96 KiB。有效位图从 `0x24040000` 起占 44 KiB。SRAM2 在 `0x30004000`、`0x30004800` 分别保留 2,048 B RX 和 64 B TX。系统 DTCM 另留 16 KiB 栈和 512 B 堆，命令及 RAM 派生工程分别扣除 12 B 和 4 B 的链接对齐空隙。
- `acceptance.json` 比对每个工程的 ELF、链接 MAP、二进制和 Intel HEX。解析内存区、向量、代码、数据、BSS、堆栈及固定池，检查地址、长度、重叠和 512 KiB Flash 边界。首次生成与重新构建都独立比较 32 个文件。CubeMX 会按所在目录改写 `ProjectManager.CustomerFirmwarePackage`，因此不同目录下生成的 .ioc 与取证文件的哈希可以不同。

## 时钟寄存器交叉验证

每次复核均从重新编译的 8 份 BIN 与 2 份临时 OSPI 绑定 BIN 的复位向量出发。全新模拟机执行 ARM 指令，外设就绪状态由夹具提供。原始工程必须执行至 HAL 成功后的主循环，错误处理死循环会被拒绝。派生镜像必须进入接收入口。每个镜像读取 24 个寄存器，再将快照放入另一台独立的 M7 模型，实际调用固定版本 CMSIS 与 HAL 的时钟查询函数。每个镜像的 9 个查询值均与寄存器解码相同，重复两次原始结果一致。测试另外执行 SysTick 中断一次并检查 `uwTick` 恰好增 1。

`--clocks` 保存题头所示新文件。当前复核文件 SHA-256 为 `259025756a01248f44ecc6ab4f69e322e24a6e0e2099661954eb2f852648b49d`。内含总表与每个 BIN 的摘要、解码脚本和 ST 读取器的版本依据。`bind-rx0` 与 `bind-rx2` 的 `project` 值为空，表示临时绑定测试。`measured_hz` 为空。若板上 HSE 确为 25 MHz，PLL1 的 M/N/P 为 5/104/1，PLL2 的 M/N/Q 为 5/96/4。USART3 的 BRR 为 40，SysTick 每次 520,000 个 CPU 周期。OSPI 的 65 MHz 仅为内核频率除以分频数。

[ST RM0468 §4.9.1](https://www.st.com/resource/en/reference_manual/dm00603761-stm32h723733-stm32h725735-and-stm32h730-value-line-advanced-armbased-32bit-mcus-stmicroelectronics.pdf#page=194)给出 `FLASH_ACR` 的复位值为 `0x37`。实验观测到 HAL 在切换到 PLL 时保留 7 个等待周期，随后才将低四位降为 3。写时序字段见[同手册表 16](https://www.st.com/resource/en/reference_manual/dm00603761.pdf#page=161)。同时注入一个有意损坏的初态 `0x07`，只改变写时序位。结果如下。

| 条件 | 切换至 PLL 时 | 初始化结束 | 验证结果 |
|---|---|---|---|
| 全部 10 个镜像，初态 `0x37` | `0x37` | `0x33` | 符合目标配置 |
| 原始基础和 OSPI 共 4 个，初态 `0x07` | `0x07` | `0x03` | 写时序仍错误，独立检查器必须拒绝 |
| 命令、RAM 和临时绑定共 6 个，初态 `0x07` | `0x37` | `0x33` | 运行时显式修正并检查 |

因此原始工程依赖复位状态。不能假定任意引导程序跳转时都满足它的前置条件。模拟器未读取或写入真实芯片，也未在此测试中执行 Flash 擦写。原生寄存器固件另有 [9 组时钟测试](firmware.md#从启动寄存器独立复核名义时钟)。

## USART 发送与芯片勘误

**旧版 TX 忙时可能覆盖在途数据。** 在 M7 模型中完成 RESET 和 FILL 后，向发送区填入已知内容，再分别注入 HAL 已经发送、只有 DMA 使能位被置位、DMA 完成但 UART 传输完成中断尚未到达三种异常，随后提交 COPY。命令和 RAM 各有两个 RX 配置。旧版 12 次都改写前 52 字节，单独置 EN 时甚至可能改写原描述符。新版先检查 UART 发送状态、TX DMA 句柄与锁、Stream 1 使能位、USART 的 DMAT 请求及 TCIE 中断，再允许写入 64 B 的发送缓冲区。12 次均记录故障 12，发送区无写入，长度及控制寄存器保持不变。原始记录见 `runs/lab-h723-v3/busy/busy-v{1,3}.json`。

固件线把以上三种异常扩展为每镜像 10 种状态。旧版 40 次均覆盖 TX 数据，其中 20 次在 200,000 条模拟指令内没有报错。新版 40 次都保留原始缓冲区和 DMA 描述符，并报告故障 12。独立检查器还识别 62 个寄存器错误输入。下面的试验覆盖四个原生和八个 HAL 相关镜像、共 36 个阶段。该结果单独统计，与前面的 12 次有重叠。

```sh
python3 -B tests/firmware/test_routes.py --wheel "$wheel" --st-root "$st" \
  --suite "$suite" --output "$audit/routes"
sha256sum "$audit/routes/snapshots.json"
```

此次联合副本的 `runs/lab-h723-v3/routes/snapshots.json` 与固件线三次复测得到相同的 SHA-256 `899b9cab1c918229bda5e3cae4bcf5394ed4e28fad53650993342477b3fdc548`。历史版记录保留在 `runs/lab-h723-v3/legacy-review/`。

控制循环只在前台发起 TX。RX 长期工作在循环 DMA 模式，故只检查 HAL 的发送状态。此时 COPY 已可完成本地写入，未收到应答不能证明命令未生效。Host 应按 [ISA 的重放规则](../ISA.md)处理同代重发和失联隔离。

依据 [ST ES0491 Rev 9 §2.5.1](https://www.st.com/resource/en/errata_sheet/dm00625312-stm32h72xx73xx-device-errata-stmicroelectronics.pdf#page=11) 和 [§2.19.3](https://www.st.com/resource/en/errata_sheet/dm00625312-stm32h72xx73xx-device-errata-stmicroelectronics.pdf#page=30)，USART 的 DMA 流遇到并发传输存在锁死风险。原生模板已在 USART3 的 RX、TX 流使用 `DMA_SxCR` 第 20 位选择备用握手。固定版本 HAL 在初始化这些请求时也设置 `DMA_SxCR_TRBUFF`。此位不能推广给其他外设。软件检查能核实寄存器写入，实际并发压力下的链路可靠性须在目标硅版本复测。

[同一勘误 §2.8.5、§2.8.7](https://www.st.com/resource/en/errata_sheet/dm00625312-stm32h72xx73xx-device-errata-stmicroelectronics.pdf#page=15)涉及 OCTOSPI 读采样与自动拆分。当前驱动要求 SDR 传输均含指令和地址，各至少 8 bit，最多 8 线，数据前至少两个时钟。实验配置采用时钟模式 0，无 DQS，关闭自动拆分。若后续对端改变时序、DQS、地址或访问方式，应重新核对受影响的勘误和实测波形。

## 19 位地址能否完整覆盖 8 扇窗口

这里分开核对设备容量、单条命令的地址字段和对端授权。每扇 65,536 B，8 扇首尾相接，字节偏移范围 `0x00000–0x7ffff`。HAL 的 `DeviceSize=19` 对应 `DCR1.DEVSIZE=18`。本测试发送 24 位地址字段，高 5 位为零。不能把 24 位字段当成可任意访问的 16 MiB 空间。

[独立的模型测试](../../tests/firmware/port/test_linear19.py)从 RX0、RX2 两个 Linux 生成工程核对 OCTOSPI1、260 MHz 内核、4 分频、MDMA 通道 0 和请求 22。另编译不含复位向量的测试 ELF，使用合成寄存器，不走 CubeMX 复位入口或 HAL 串口。物理协议字段为空。保留 3 个原有回放 ELF 的 SHA-256，核实没有改写原回放。

| 测试 | 模型实际观察 |
|---|---|
| 窗口 0 和 7 双向整窗 LOAD、STORE 与 FLUSH | 64 个分段，4 次成功提交，回读 131,072 B 全部相同，触及 `0x7ffff` |
| 已成功的 STORE 原帧重发 | 两次均重放应答，提交数不增加 |
| 最后一次写入少 1 B | 只写 65,535 B，STORE 错误 14、明细 4，FLUSH 错误 11，新增可见数据 0 B |
| 控制器、映射、时钟等配置反例 | 拒绝 11 组错误绑定 |

服务器保留 `runs/lab-h723-v3/linear19/`。独立重跑后 `evidence.json` 的 SHA-256 为 `d9d29329428e059b0eb496661b60535194cd6601630a7c92c29c4fa70cf7c1a8`。以下命令沿用本页开头的变量。`--verify` 从头执行，另行比较结果。

```sh
python3 -B tests/firmware/port/test_linear19.py --st-root "$st" --wheel "$wheel" \
  --suite "$suite" --output "$audit/linear19"
python3 -B tests/firmware/port/test_linear19.py --st-root "$st" --wheel "$wheel" \
  --suite "$suite" --verify "$audit/linear19"
```

四节点[计算回放](acceptance.md#四节点控制与计算)使用另外的原生串口镜像和合成的 24 位设备映射，覆盖 OCTOSPI1、OCTOSPI2 和不同 MDMA 通道，假设 120 MHz 内核、4 分频。这里对 19 位映射的检查不能给四节点回放补上真实引脚、时钟或交换机的证明。

### 用实际生成的 HAL 初始化做短传输

[联合测试](../../tests/firmware/port/test_hal19.py)在临时目录复建两路 Linux OSPI 资源工程，重新链接各自的生成对象、HAL、MSP 与中断处理程序。每路使用独立的测试 ELF，没有复位向量。按符号调用 `ExitRun0Mode`、`SystemInit`、生成的 `main`，核对电源、时钟和初始化次序，再接入受控的测试入口。调用的中断处理程序来自编译产物，投递时刻由模型控制。原工程和禁止对外发令的资源绑定保持不变。

| 每路的场景 | RX0、RX2 分别观察到的结果 |
|---|---|
| 正常收发、原帧重放与接收环回绕 | 各 41 对 UART 帧，35 次 STORE 重试不重复提交，接收回绕 1 次，4 次传输提交，共核对 128 B |
| 末次 STORE 只传 63/64 B | 错误 14、明细 4，重试返回同一错误。FLUSH 错误 11。用独立空闲窗口逐字节检查目标 64 B，均不可读。早先提交区仍能预取 |
| 不提供模拟对端授权 | LOAD 错误 14、明细 3，没有发出任何 OCTOSPI 指令 |

该测试还禁止 CPU 直接搬运数据寄存器。模拟的外设和 DMA 完成数据移动，DDR、授权、对端和中断投递仍为软件模型。这里确认的是生成代码和驱动在这些条件下能协同执行，尚未验证上电、引脚、真实协议或总线速度。

```sh
python3 -B tests/firmware/port/test_hal19.py --st-root "$st" --wheel "$wheel" \
  --suite "$suite" --output "$audit/hal19"
python3 -B tests/firmware/port/test_hal19.py --st-root "$st" --wheel "$wheel" \
  --suite "$suite" --verify "$audit/hal19"
```

服务器的 `runs/lab-h723-v3/hal19/evidence.json` 复建摘要为 `d8b595077daff413f0939d3d9470234e076707cc963bf0be16b50a7ef635e347`。数据口带宽取不同假设时的敏感性另见[单因素对照](acceptance.md#65-mhz-控制器与-64-mbs-基准)。

### 从短搬运进入四节点数值生成

[实时反馈核验](acceptance.md#实时选词和四节点-hal-初始化)另有四颗独立的 Cortex-M7 同时保留各自的初始化状态、逻辑编号、命令和本地存储。四颗均执行所选 RX 配置的原始生成代码，使用 OCTOSPI1、MDMA0、8 个 64 KiB 窗口。`DeviceSize` 控制的地址范围为 19 位，线上的地址字段仍为 24 位。这一层额外验证了控制端对每个节点的授权、跨窗口数据、HAL 的收发和中断、提交后的逐层计算与主控选词。

测试对象通过 `--wrap=fw_ospi_bind` 注入逻辑编号，原固件绑定函数与生成代码不改动。两套无向量测试 ELF 的 SHA-256 以 `404ce214dba1`、`43eef7afd33f` 开头，对应 RX0 和 RX2。每路从同一份实际工程重编，检查源文件、工程回写后的 `.ioc` 和原始 ELF、BIN、HEX、MAP，再把计算所需对象与测试包装函数一起重新链接。该实验不会向设备发送数据。物理层、引脚连接、实际芯片代次、调试路径与交换对端仍需单独确认。

[M7 注意力分块复核](acceptance.md#m7-注意力分块复核)沿用两路测试 ELF，在零基位置 127/128、255/256、383/384 和上下文终点核对增加历史块时的实际数据搬运。独立脚本重建带 CRC 的命令与应答帧，按 4 KiB 分段重算 AXI 地址及传输数据摘要。每轮保留 4 个节点的时钟、IRQ 和 HAL 状态，单独验证第 4 个节点只应答启动帧。

## 验证边界

1. [基础输入](../../configs/lab/SiANT_H723ZE.ioc)与[八线输入](../../configs/lab/ospi1/SiANT_H723ZE.ioc)锁定后，只允许切换 RX0 或 RX2。工具在临时 HOME、独立命名空间和 Xvfb 中以 `-q` 运行。此次无需联网登录，换版本或安装环境后不能推定仍可离线生成。
2. 每次运行保留 `mx.log`。隔离时有 6 条目录连接错误、73 条警告，基础与八线工程分别有 20 和 43 条参数提示，两者还各有一条虚拟引脚 `VP_RIF_VS_RIF1` 提示。检查会复核预期日志、实际生成的配置、引脚 CSV、源码、强中断向量和反汇编。早期 `boards/rx0` 和 `boards/rx2` 缺 HAL SysTick，有效输入只用 `hal-tick-rx0` 与 `hal-tick-rx2`。
3. 命令和 RAM 启动使用显式 Cortex-M7，初始化后必须读回模型编号 10 并通过 `vcvt.f64.f32`。旧 `out/st/commands` 未证明实际 CPU 型号，不纳入 M7 结论。每对工程共验证 174 帧，故障矩阵分别覆盖 18 与 20 种情况。RAM 操作数损坏须在开启 UART 前中止。
4. OSPI 绑定只检查控制器、引脚、时钟来源、IRQ、分频、请求和 FIFO。每路 87 帧、6 种异常，临时映像的模拟对端拒绝一切外部访问。另有[四节点固件回放](acceptance.md)，其合成 MMIO 使用 MCU 指令集模型，控制端点由宿主 C 执行。两套实验均未接入真实窗口对端。

在实板前需按[固件手册](../FIRMWARE.md#接入第一块实板时一次收齐的资料)取得原理图、目标与路径映射、可写扇区、实际时钟和对端协议。没有这些信息时保留只读核验和本地仿真，不能授权烧录。
