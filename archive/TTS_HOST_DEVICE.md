# TTS 上位机↔下位机通信与任意长文本接力说明

> 适用代码快照：`release/Bolkey06.1_2026-06-01`，核对日期 2026-07-29。
> 本文只陈述当前代码、`TTS_CAPACITY.md`、`PROGRESS.md` 和芯片参考手册中可核对的事实。
> 真机尚未确认的行为明确标为“未确认”。

## 总览与三层上限

当前链路不是“把无限文本塞进一帧”，而是三层协作：

| 层 | 生产上限 | 谁负责切分 | 超限处理 |
|---|---:|---|---|
| 应用总文本 | 逻辑上不限总块数 | 上位机 `play_audio` 循环接力 | 连接、内存或任一块失败时停止 |
| BLE TTS 块 | 每块 UTF-8 Data **≤1024 字节** | 上位机 `_split_tts_utf8_chunks` | `write_tts` 对 >1024B 直接报错；固件也拒绝 |
| 芯片合成段 | 每段 UTF-8 **≤102 字节** | 固件 `TTSModuleSpeakLong` | 句读/UTF-8 边界切段，逐段等待播完 |

这里的“无限”是：上位机不限制总块数，每块 ≤1024B，固件再切成 ≤102B
的芯片段，块间用 B6 `0x05` 接力。因此总长度靠重复有限块扩展，而不是
单帧无限；实际运行仍受主机内存、BLE 连接寿命和错误止损约束。

芯片参考手册出现“4K”“4000 字节”和 16×256=4096 字节三种口径。
这是芯片文本/缓存的理论资料，不是当前产品 BLE 单块许可；生产值仍是
BLE Data 1024B、`SpeakLong` 段 102B，不得因手册写约 4K 抬高常量。

GATT 分片是第四个容易混淆的传输细节，但不是新的文本容量许可：

- `write_tts` 先构造一份完整 B1 帧；
- 再按 `ATT 最大写长度 = MTU - 3` 切成若干字节片；
- MTU 无效或小于 23 时按 MTU=23、单片 20B 处理；
- 固件把这些片重新组装为同一份 B1 帧；
- GATT 片边界可以落在 UTF-8 字符中间，因为固件先按字节重组，完成后才解释 Data。

## 端到端时序（Blockly→play_audio→BLE→固件→芯片）

Blockly 生成/执行层最终调用 `MagosRobot.play_audio(text)`。
上位机完成 1024B 分块、B1 组帧和 MTU 分片；固件重组 B1 后异步播报，
再由 `SpeakLong` 完成 102B 分段、I2C 下发和逐段等待。
整块结束时固件回 B6 `0x05`，上位机才决定是否发送下一块。

```mermaid
sequenceDiagram
    participant App as Blockly / play_audio
    participant Host as BLE.py / write_tts
    participant FW as BLE_CTRL.cpp
    participant Chip as TTS.cpp / 芯片

    App->>Host: prepare_tts_completion()
    App->>Host: 发送块 N（UTF-8 ≤1024B）
    Host->>FW: B1 完整帧，按 MTU 分成多个 GATT 片
    FW->>FW: 重组并校验 Len/帧尾
    FW-->>Host: B1 写响应 status=0（已受理）
    loop 块内每段 UTF-8 ≤102B
        FW->>Chip: Speak / I2C Start
        FW->>Chip: Query FD 00 01 21
        Chip-->>FW: Busy 0x4E / Idle 0x4F
    end
    FW-->>Host: AA 55 B6 05 01 ok 0D 0A
    Host-->>App: completion Event
    alt ok=1 且还有下一块
        App->>Host: 发送块 N+1
    else 超时或 ok=0
        App->>App: 放弃剩余文本并记错误
    end
```

必须区分两个返回点：

- B1 写响应：固件已经受理并创建播放任务；
- B6 `0x05`：播放任务已经完成整块，并给出最终 `ok`。

**受理即回不等于播完。**
如果把 B1 写响应当作播完，马上发送下一块，新块可能覆盖仍在播放的旧块，造成叠音或丢字。

最后一块维持现有 `play_audio` 语义：

- 等待 GATT 写 Future 完成；
- 不等待最后一块的 B6 `0x05`；
- 最后一块发送完成后 `play_audio` 即返回。

## 上位机实现

### BLE 连接

连接与收发都在 `HttpServer/mylib/BLE.py`：

| 环节 | 当前实现 |
|---|---|
| 扫描/连接 | `BleakScanner` 按地址或名称寻找，`BleakClient(...).connect()` |
| 写特征 | `6E400002-B5A3-F393-E0A9-E50E24DCCA9E` |
| 通知特征 | `6E400003-B5A3-F393-E0A9-E50E24DCCA9E` |
| 收发调用 | `start_notify(..., notification_handler)` / `write_gatt_char(...)` |

固件侧的 BLE 服务/特征注册不在本文指定的 `BLE_CTRL.cpp` 事实范围内。
本文只确认 `BLE_CTRL.cpp` 接收数据后进入队列，并通过 `esp_ble_send_data_to_host` 回传响应/通知。

### `play_audio` 的块级控制

入口位于 `HttpServer/mylib/Magos.py`：

- `TTS_MAX_UTF8 = 1024`；
- 输入先转为 UTF-8 字节；
- 空文本直接跳过；
- 无 BLE worker 或无 `write_tts` 时记录失败并返回；
- 多块播放受 `_play_audio_lock` 串行保护；
- 单块文本只写一帧，不等待播完通知；
- 多块文本在每次发送前清空完成事件，避免误用旧通知；
- 非末块等待完成事件；
- 最后一块写完即返回。

主机分块优先级是：

1. 在 1024B 窗口内找最后一个句末：`。？！.!?`；
2. 没有句末时找最后一个逗号：`，,`；
3. 都没有时退到窗口内最后一个合法 UTF-8 字符边界。

分块函数返回的是字节块，每块均可独立按 UTF-8 解码。
所有块按顺序拼接应与原文 UTF-8 字节完全相同。

### 写超时与播放超时

两种超时不能混用：

| 超时 | 公式 | 含义 |
|---|---|---|
| GATT 写超时 | `max(3s, 3s + (块字节数/200)*1.5s)` | 只覆盖多片写入 |
| 非末块播放超时 | `(块 UTF-8 字节数/3)*0.25s + 5s` | 等待 B6 `0x05` |

写 Future 成功不表示声音播完。GATT 片间 10ms 仅是传输节奏，也不能代替 B6。

### B6 `0x05` 事件

通知解析器要求 B6 Target=`0x05`、Payload 长度为 1，且值只能是 `0/1`。
合法通知写入 `_tts_completion_ok` 并设置 `_tts_completion_event`：

| 等待结果 | 动作 |
|---|---|
| `True`（ok=1） | 允许发下一块 |
| `False`（ok=0） | 停止剩余块 |
| `None`（超时） | 停止剩余块 |

## 下位机实现

### BLE 分片重组

固件 GATT 回调把字节复制进 `Rx_xQueue`，`processReceived_Task` 再调用
`processReceivedData`。TTS 起始片匹配 `AA 55 02 B1`；Len 是 u16 小端，
Data 从偏移 6 开始，完整帧总长 `8+Len`。Len >1024 或帧尾错误会重置；
完成日志为 `reassembly complete utf8=N`。

半包空闲超过 400ms会重置；另一条完整非 TTS 命令也会放弃当前 TTS 半包。

因此不要在同一 TTS 帧尚未组完时穿插别的协议帧。

### B1 受理路径

完整帧进入 `processDeviceWrite(0xB1, data, len)` 后再次检查 1024B 上限，
停止 MP3；未发现已有 `[v` 控制标记时前置 `[h0][v6][e0]`。
固件分配文本/请求内存并创建栈 6144 的异步 `tts_speak_task`，
随后用 `sendResponse(0x02, 0xB1, status)` 回写受理状态。

代码注释明确：`status=0` 只表示已受理，实际 I2C 结果看播放任务。

### 块内 `SpeakLong`

`tts_speak_task` 根据加前缀后的 UTF-8 长度选择：

- `n <= 102`：调用 `TTSModuleSpeak`，然后显式等待本段播完；
- `n > 102`：调用 `TTSModuleSpeakLong`。

`SpeakLong` 的每段上限由 `TTS_SEGMENT_MAX_UTF8=102` 固定。
它按 UTF-8 字符遍历；只有当前候选段已达到 24B，才记录句读切点。
随后优先强句读，再选弱句读，最后退到合法 UTF-8 边界。
强句读包括换行、句号、问号、叹号、分号等；弱句读包括顿号和逗号。

每段调用 `TTSModuleSpeak`，失败时同段重试一次；仍失败则整块失败。
成功后调用 `wait_tts_playback_done`，包括末段在内都须播完才继续或返回。

### 芯片 I2C 帧与播放等待

当前 `TTSModuleSpeakEx` 把 UTF-8 转为 16 位 Unicode，使用 Start `0x01`、
PAGE `0x03`，构造
`FD + FLEN_BE + 01 + 03 + Unicode TEXT + 2B checksum`，
再通过 `i2c_bus_write_data` 写入，并只把 `0x41/0x4E/0x4F` 视为可接受状态。

代码会额外附加两字节累加和，而芯片参考手册的 Start 示例没有展示该尾部。
这是当前代码与手册示例的差异，未经真机协议回归不要改。

播放等待优先发送 Query `FD 00 01 21`：每 150ms 一轮，每轮最多读 3 次，
读取间隔 5ms。`0x4E` 是 Busy、`0x4F` 是 Idle；见过 Busy 后的 Idle，
或达到直接 Idle 最小时间，才判完成。连续 8 次没有 Busy/Idle 后，
本次开机切 `hold_fallback`。

回退参数是 200ms/字 + 400ms，最小 800ms；字符数估算使用 `seglen_utf8/3`。

芯片手册只确认 Query 用于查询 Busy/Idle。
它没有确认是否先回 `0x41`，再回 `0x4E/0x4F`，也没有给出状态间隔；该返回顺序仍是**未确认**。

### 整块完成上报

短文本完成显式 wait，长文本由 `SpeakLong` 等完所有段。
随后 `tts_speak_task` 才打印：

```text
[BLE][TTS] speak_task done ok=N utf8=N ...
```

紧接着调用：

```text
sendResponse(OP_Robot_about, 0x05, &report_ok, 1)
```

因此 B6 `0x05` 粒度是“整块”，不是块内每个 102B 段。

## 无限字节接力（B6 0x05）

### 正常路径

超过 1024B 时，上位机循环“切 ≤1024B 块 → 清事件 → 发 B1 → 非末块等
B6 `0x05` → ok=1 再继续”；最后一块只等 GATT 写完。固件对每块执行
“重组 → B1 受理响应 → 异步切 ≤102B 段 → 逐段播完 → B6 `0x05`”。

### 完整示例：2204B 中文长文

以下输入按当前 `_split_tts_utf8_chunks` 实测，换行也属于原文：

```text
世间长路漫漫，岁月流水迢迢，我们每个人，都是行走在时光里的普通人。从呱呱坠地到蹒跚学步，从懵懂年少到沉稳成年，从一腔热血到温和从容，人生数十年光景，看似漫长，实则转瞬即逝。光阴从不为任何人停留，风雨从不偏爱任何人，喜乐从不亏欠任何人，所有的经历、所有的遇见、所有的得失起落，最终都会化作生命里最厚重、最温柔的沉淀。我们常常在奔波中焦虑，在得失中迷茫，在喧嚣中迷失，在遗憾中纠缠，却忘了生活最本真的模样，从来不是极致的圆满，而是平凡的安稳，是烟火的温暖，是岁岁年年的安然如常。人生一路走来，看过春花秋月，走过寒暑交替，历经人情冷暖，尝遍酸甜苦辣，才慢慢懂得，活着，本身就是一场盛大的修行，平凡，本身就是最珍贵的幸福。
年少的时候，我们总以为人生应该热烈张扬，应该轰轰烈烈，应该策马天涯、奔赴山海，应该活成耀眼的模样。那时候的我们，眼里有光、心中有梦，不惧前路风雨，不畏世事艰难，总觉得未来辽阔、来日方长，总相信只要拼命奔跑，就能挣脱平庸，就能抵达理想的彼岸。我们向往远方的城市，向往未知的风景，向往与众不同的人生，厌倦故乡的平淡，嫌弃日子的琐碎，迫不及待想要长大，想要逃离安稳的日常，想要去闯荡、去折腾、去证明自己的不凡。年少的热血滚烫而纯粹，年少的执念热烈而倔强，我们带着一身孤勇奔赴前路，以为人生尽是繁花似锦，以为前路尽是坦荡光明，却不曾知晓，世间所有的盛大，终会归于平淡，所有的热烈，终会归于沉静，所有的闯荡，终会回归寻常烟火。
随着年岁渐长，我们一步步走出校园，走进社会，走进真实的人间烟火，才慢慢看清生活的真相。真实的人生，从来不是偶像剧里的光鲜亮丽，不是诗词里的风月温柔，而是日复一日的奔波忙碌，是柴米油盐的琐碎平凡，是无人知晓的咬牙坚持，是跌跌撞撞的不断成长。
```

| 块 | UTF-8 字节数 | 结尾 | 非末块等待上限 |
|---:|---:|---|---:|
| 1 | 921B | `……最珍贵的幸福。` | 81.75s |
| 2 | 925B | `……回归寻常烟火。` | 82.08s |
| 3 | 358B | `……跌跌撞撞的不断成长。` | 不等待 |

实际发送顺序是：`B1(921B)` → 等 `B6 05 ok=1` → `B1(925B)` →
等 `B6 05 ok=1` → `B1(358B)` → GATT 写完成后返回。第 2、3 块开头的
换行字节会原样保留；三块按序拼接为原文 2204B，零丢失、零重复。

### 失败止损

以下任一情况都停止发送剩余块：

- GATT 写 Future 抛异常或写超时；
- 等待 B6 `0x05` 超时；
- B6 `0x05` 收到 `ok=0`；
- 多块模式缺少完成事件接口。

停止后只记错误日志，不盲目续发。
这是“无叠音”优先级高于“尽量读完”的主动止损。

固件不上报时，上位机不会永久卡死：
等待公式到期后返回失败并放弃后续块。

### 预期日志顺序

正常接力应看到：

```text
固件: [BLE][TTS] reassembly complete utf8=...
固件: [TTS] segment ... / playback done ...
固件: [BLE][TTS] speak_task done ok=1 ...
上位机: [BLE][TTS] B6 0x05 completion ok=1
固件: [BLE][TTS] reassembly complete utf8=...   # 下一块
```

如果下一块的 `reassembly complete` 出现在上一块 `speak_task done` 之前，
优先检查上位机是否错误地把 B1 写响应当成了播完通知。

## 帧格式表

| 方向/用途 | 帧格式 | 长度字段 | Data/状态语义 |
|---|---|---|---|
| 上位机→固件：TTS B1 下发 | `AA 55 02 B1 LenLo LenHi Data... 0D 0A` | u16 小端，仅 Data 字节数 | UTF-8 Data ≤1024B |
| 固件→上位机：B1 写响应 | `AA 55 02 B1 01 status 0D 0A` | u8，固定 1 | `status=0` 表示已受理，**不表示播完** |
| 固件→上位机：整块完成 | `AA 55 B6 05 01 ok 0D 0A` | u8，固定 1 | `ok=1` 成功；`ok=0` 失败 |
| 上位机→BLE：GATT 字节片 | B1 完整帧的连续切片 | 无独立业务长度 | 每片最多 `MTU-3`，不是独立 TTS 帧 |
| 固件→芯片：Start | `FD FLEN_H FLEN_L 01 03 TEXT16... checksumHi checksumLo` | 当前代码为 u16 大端 | 当前代码 UTF-8 转 16 位 Unicode，附加 2B 累加和 |
| 固件→芯片：Query | `FD 00 01 21` | u16 大端，值 1 | 查询 Busy/Idle |
| 芯片→固件：状态字 | 单字节 | 无 | `0x41` 收令；`0x4E` Busy；`0x4F` Idle |

整块成功通知固定为 `AA 55 B6 05 01 01 0D 0A`；
失败通知固定为 `AA 55 B6 05 01 00 0D 0A`。

不要给 B1 和 B6 套同一种 Len：

- B1 TTS 下发是两字节 u16 小端；
- `sendResponse` 生成的 B1 响应和 B6 通知都是一字节 u8 Len。

## 关键文件索引

### 上位机：改这里

| 文件 | 关键符号 | 修改责任 |
|---|---|---|
| [`HttpServer/mylib/Magos.py`](HttpServer/mylib/Magos.py) | `TTS_MAX_UTF8`、`_split_tts_utf8_chunks`、`_tts_playback_timeout_sec`、`play_audio` | 总文本切块、等待/止损、最后一块返回语义 |
| [`HttpServer/mylib/BLE.py`](HttpServer/mylib/BLE.py) | `write_tts`、`notification_handler`、`prepare_tts_completion`、`wait_tts_completion` | B1 组帧、MTU 分片、B6 解析和事件 |

修改上位机接力时，两文件必须一起审查。
只改 `play_audio` 而不改 B6 事件，后续块无法获得可靠播放门控。

### 下位机：改这里

| 文件 | 关键符号 | 修改责任 |
|---|---|---|
| [`../../magosCC/magos_test/components/BSP/BLE/BLE_CTRL.cpp`](../../magosCC/magos_test/components/BSP/BLE/BLE_CTRL.cpp) | `tts_rx_feed`、`processDeviceWrite`、`tts_speak_task`、`sendResponse` | B1 重组/受理、异步播报、整块 B6 上报 |
| [`../../magosCC/magos_test/components/BSP/TTS_Module/TTS.h`](../../magosCC/magos_test/components/BSP/TTS_Module/TTS.h) | `TTS_SEGMENT_MAX_UTF8`、Query/fallback 常量 | 生产段上限与等待参数；不可随意抬高 |
| [`../../magosCC/magos_test/components/BSP/TTS_Module/TTS.cpp`](../../magosCC/magos_test/components/BSP/TTS_Module/TTS.cpp) | `TTSModuleSpeakEx`、`TTSModuleSpeakLong`、`wait_tts_playback_done` | 芯片帧、102B 切段和真实播放等待 |

### 事实与验证资料

| 文件 | 用途 |
|---|---|
| [`TTS_CAPACITY.md`](TTS_CAPACITY.md) | 102B 实测容量、>1024 接力摘要、串口命令 |
| [`PROGRESS.md`](PROGRESS.md) | 实施决策、测试结果和已知时序演进 |
| [`BLOCKED.md`](BLOCKED.md) | 未烧录、未听感和芯片异常遗留 |
| [`../../reference/CSK4002_T0001C_AI_Reference.md`](../../reference/CSK4002_T0001C_AI_Reference.md) | 芯片命令、状态码、4000/4K 歧义和 Query 未确认项 |

## 已知坑与勿做清单

1. **不要把 B1 写响应当成播放完成。**它是受理响应；下一块只看 B6 `0x05`。
2. **不要把“无限”实现成超大单帧。**总文本可接力，单块仍必须 ≤1024B。
3. **不要把芯片手册约 4K 当作 BLE 生产上限。**4000/4K/4096 本身也有手册歧义。
4. **不要抬高 `TTS_MAX_UTF8=1024`。**固件重组缓冲和上位机校验都按此值工作。
5. **不要抬高 `TTS_SEGMENT_MAX_UTF8=102`。**105 已不稳定，108 可假成功无声。
6. **不要按字符数代替 UTF-8 字节数。**所有 1024/102 上限均按编码后字节计。
7. **不要劈开 UTF-8 字符。**主机块和固件段都必须在合法边界回退。
8. **不要用固定 sleep 替代 B6。**块级接力必须等通知；GATT 10ms 仅是传输节奏。
9. **不要在超时或 `ok=0` 后继续发。**盲发会让旧块与新块重叠。
10. **不要改变最后一块“写完即返”语义。**当前 API 不承诺阻塞到全文播完。
11. **不要忽略固件 400ms 半包超时。**GATT 分片过慢会让组包被重置。
12. **不要在 TTS 半包中穿插其他协议帧。**固件会中止当前组包。
13. **不要把 `0x41` 当成已出声。**它只表示命令帧被正确接收，实测可假成功无声。
14. **不要给 Query 编造返回顺序。**是否先 `0x41` 再 Busy/Idle 仍未确认。
15. **不要把 Query timeout 当正常完成。**Query 模式超时返回失败；只有 miss 触发后才走 fallback。
16. **不要把 200/400 回退系数随意调低。**180/100 已出现段尾吞字，140 更曾抢发。
17. **不要忽略 `0x47` 后持续无声风险。**芯片可能需重启，自动恢复尚未实现。
18. **不要忘记当前 `TTS_CAPACITY_PROBE=1`。**量产关闭是独立待办，不在接力协议中偷改。
19. **不要直接照手册删掉当前 checksum。**当前代码附加 2B 累加和，改动需真机协议回归。
20. **不要宣称真机已完成。**B6 通知、Query 返回和 >2048B 听感仍待领导烧录验收。

交接后的最低复测文本：

- UTF-8 总长度 >2048B；
- 包含句号、问号、叹号和逗号，且能产生至少 3 个 BLE 块；
- 核对零丢字、零叠音及日志顺序 `reassembly complete → playback done → speak_task done → B6 05 → 下一块`。
