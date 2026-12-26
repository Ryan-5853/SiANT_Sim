# SiANT H723 command

这是离线合成目标的独立源码工程。仅依赖 CMake 3.22+、Ninja、Python 3.10+ 和 GNU Arm Embedded 的 arm-none-eabi-gcc、objcopy、size。参考工具链是 Linux 上的 GCC 10.3.1。没有 CMSIS/HAL、CubeMX、下载器或探针依赖。未验证实物供电、时钟、选项、引脚或通信，请勿部署。

将整个目录复制到干净位置后，在该目录执行以下命令。构建目录使用新路径。

```sh
cmake -S . -B build -G Ninja
cmake --build build --verbose
python3 verify.py build
```

在 build 目录核对默认 siant-command 或独立自检版 siant-selftest 的 ELF、HEX、BIN 和 MAP。BIN 的基址、预估受影响扇区、向量、池、诊断区和各文件 SHA-256 见核验结果。manifest.json 记录源码指纹和输入版本。若源码或配置改变，核验会拒绝与原清单不一致的工程。源码工程中的能力是计划值，最终链接结果以外层 artifacts/build.json 为准。vectors.json 是独占空闲节点的离线协议向量，没有硬件访问入口。

上电设计要求冷复位、缓存和 MPU 关闭。启动先建立 DTCM 的 ECC，读取并比对 TCM/AXI 分区与 Boost 位，再初始化 AXI、D2 SRAM2、ITCM 代码及数据。USART3 使用 DMA1 循环 RX 和单次 TX，RAM 中 siant_diagnostic 保存构建 ID、节点号、初始化进度和故障。默认 self_test 位 0 检查初始数据和 CRC。链路错误时丢弃非法帧，DMA 或外设故障时停止处理并记录原因。运行时按两块独占本地池验证有效字节，Host 负责对象分配和隔离。缺少外部交换端、事件和推理能力。

独立自检版在 capabilities.json 中带有 boot_selftest 标记。它需要同一 GNU Arm 工具链中的 libm、libc 和 libgcc，在 USART 初始化前使用板内 RAM 做 2×3 GEMV、重放、尾段和 COPY 回读。结果保存在诊断区偏移 96，依次为错误号、接收字节、发送字节、分段数、提交数、重放次数及两个 F32 位模式，每项为小端 u32。通过后 self_test 位 1 置位，清除测试数据和有效位后从全新 IDLE 进入命令服务。失败则停止，fault 记录 0x20000 加内部错误号。内部 RAM 窗口独立于对外命令口，不提供外部传输和推理能力。构建检查不能证明板上已经运行自检。

寄存器布局依据 ST RM0468 Rev 3 与 DS13313 Rev 5，限 STM32H723ZET6、LQFP144、25 MHz 晶体、LDO、VOS0、PLL1P 520 MHz、Boost 关、默认 Flash 入口。真实芯片修订、勘误、时钟容差、UART 桥、缓存一致性和板级自检须另行验证。
