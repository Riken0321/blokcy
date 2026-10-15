# TTS 芯片单次合成容量测定

> 完整上下位机联调与任意长文本接力说明见 [`TTS_HOST_DEVICE.md`](TTS_HOST_DEVICE.md)。

## 生产常量

- `TTS_SEGMENT_MAX_UTF8` = **102**（2026-07-28 真机稳定有声；曾为 180）
- 方法 A：长文走 `SpeakLong`，每段（含末段）主动发 Query `FD 00 01 21` 等真实 **BUSY→IDLE**；连续 8 次无 Busy/Idle 才切 `hold_fallback=200ms/字+400ms`，勿用固定 sleep。

## 测定结论（prefix=yes，`[h0][v6][e0]`）

| 档 | out | hear | 备注 |
|----|-----|------|------|
| MAX_SUCCESS | **102** | y | 稳定可重复 |
| UNSTABLE | 105 | y/n | 不可作生产上限 |
| FIRST_STABLE_FAIL | 108 | n | 常 `status=0x41 accepted=1` 假成功无声 |
| 更大 | 192+ | n | 可见 `0x47` 拒包 |

```text
MAX_SUCCESS: prefix=yes out=102 (stable)
UNSTABLE: out=105
FIRST_FAIL: out=108 status=0x41 accepted=1 hear=n
RECOMMEND_SEGMENT_MAX: 102（本次按领导拍板；0.85 余量 87 另开任务）
```

注意：`accepted=1` / `0x41` **不等于**出声。失败后芯片可能卡死（短句也哑）直至重启——恢复逻辑本轮不做。

## >1024 接力协议：B6 0x05

- 上位机把任意长文本切成 UTF-8 Data **≤1024B** 的块；窗口内依次优先句号/问号/叹号、逗号、UTF-8 字符边界。
- 每块仍走现有 `0x02/0xB1/u16 LE Len` 写路径；固件受理时照旧立即回写响应，不改变 `0xB1` 语义。
- 固件在整块 `TTSModuleSpeakLong`/`TTSModuleSpeak` 返回后上报 `AA 55 B6 05 01 [ok] 0D 0A`，`ok=1` 成功、`0` 失败；块内 102B 分段不上报。
- 上位机仅在还有后续块时等待 B6 `0x05`；收到 `ok=1` 才发下一块，末块发送完成即返回。
- 等待超时为 `(本块 UTF-8 字节数/3)*0.25+5s`；超时或 `ok=0` 均放弃剩余文本并写错误日志，禁止盲发以防叠音。
- 真机串口预期：`reassembly complete` → `speak_task done` → 上位机收到 `B6 05` → 下一块 `reassembly complete`。

## 启用探测

**当前仍默认 `TTS_CAPACITY_PROBE=1`**（量产关闭另开任务）。

1. 编译烧录固件
2. 串口 115200，应看到 `[TTS][CAP] probe ENABLED`
3. 量产：[`TTS.h`](../../magosCC/magos_test/components/BSP/TTS_Module/TTS.h) 改回 `0`，或 `-DTTS_CAPACITY_PROBE=0`

## 串口命令

| 命令 | 含义 |
|------|------|
| `tts_cap_help` | 帮助 |
| `tts_cap <utf8>` | 单次；**带** `[h0][v6][e0]`，总 UTF-8=`utf8` |
| `tts_cap_raw <utf8>` | 单次；无前缀 |
| `tts_cap_scan <start> <end> <step>` | 阶梯扫描（带前缀）；档间等 IDLE |

日志：`[TTS][CAP] utf8=N ... status=0xSS i2c=OK|FAIL accepted=0|1 ... hear=?`  
`hear=?` 须人工填写。

## BLOCKED（本文件摘要）

- >1024 接力尚未烧录和听感终验；复测使用 >2048B、含句号长文，确认零丢字、零叠音及块间停顿。
- 听感终验：领导烧录后用 >102 含句号长文听；串口应见 SpeakLong / segment / **playback done after**；Query 不可用时 200/400 fallback 允许 ~6.2s 级 done，优先无吞字
- 0x41 卡死恢复、余量 87、关 CAPACITY_PROBE → 见 `BLOCKED.md`
