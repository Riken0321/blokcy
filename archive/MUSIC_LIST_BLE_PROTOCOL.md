# 音乐列表 BLE 上行协议（给 Host / App 对接 AI）

> 适用：Magos 上位机接收端契约。  
> 真源（只读核对）：`HttpServer/mylib/BLE.py`、`tests/test_voice_b6_report.py` 帧构造、`docs/上位机下行协议手册.md` 相关节。  
> 核对日期：2026-07-31。  
> **本文不修改任何业务代码**；Flutter / 手机 App 侧按本文修自己的组帧与解析。

## 0. 角色与通道（先分清）

| 角色 | 做什么 |
|------|--------|
| Host（如 Flutter `BleHostService`） | 作为 BLE 外设，把本地 `.mp3` **歌名列表**一帧一帧 notify 给中心设备 |
| App / MagosBack | 作为中心，收 NUS Notify，按字节切帧，累积歌名，静默超时后认为列表结束 |

Magos **网页前端不直接读这些 BLE 帧**；它读 HTTP `/api/music_data`。  
若你对接的是 MagosBack / 兼容同一契约的 App，必须按下面的 **NUS 二进制帧**解析。

物理通道（MagosBack）：

- Notify UUID：`6E400003-B5A3-F393-E0A9-E50E24DCCA9E`
- Write UUID：`6E400002-B5A3-F393-E0A9-E50E24DCCA9E`

## 1. 通用帧格式（硬契约）

```text
[AA 55] [OpCode 1B] [Target 1B] [Len 1B] [Data Len 字节] [0D 0A]
```

| 字段 | 值 |
|------|-----|
| Header | 固定 `AA 55` |
| OpCode | 音乐列表相关用 `0xB6` |
| Target | 子命令，见下表 |
| Len | **单字节**，Data 的 UTF-8 字节数，**最大 255** |
| Data | 载荷 |
| Footer | 固定 `0D 0A`（CR LF） |

缺 Footer、Len 与真实 Data 长度不符、或把整帧当 UTF-8 字符串解码，都会导致「扫到了但读不了」。

## 2. 音乐列表专用帧

### 2.1 同步开始（可选，推荐）

```text
AA 55 B6 04 00 0D 0A
```

- Target=`0x04`，Len=`0`
- MagosBack：清空当前同步会话并开始收歌
- **没有这帧也可以**：收到第一首 Target=`0x03` 时会**隐式开同步**

完整 hex：

```text
aa55b604000d0a
```

### 2.2 单首歌名（一首一帧，必发）

```text
AA 55 B6 03 [LEN] [UTF-8 文件名...] 0D 0A
```

- Op=`0xB6`，Target=`0x03`（BGM 歌名）
- Data = 文件名 UTF-8（可带 `.mp3`）
- **禁止**把整张列表塞进一帧 JSON

MagosBack 收到后：`utf8.decode(Data)` → 写入同步列表（去重、规范化）。

### 2.3 收尾（没有单独「结束帧」）

MagosBack 默认约 **1.2 秒**收不到新的 `0x03` 歌名帧，就判定同步结束并落盘。  
App 侧若自己维护列表，也应用「静默超时」或显式结束策略，不要永远等下一首。

### 2.4 Target `0x04` 双义（极易踩坑）

| Len | MagosBack 含义 |
|-----|----------------|
| `0` | 音乐列表同步开始 |
| `>0` | 尝试按**音色 ID**解析（19 位数字），**不是歌名** |

不要用 `B6 04` + 文件名上报歌曲。

## 3. 完整 hex 样例（可自测）

### 3.1 短名 `test.mp3`（Len=8）

```text
aa55b60308746573742e6d70330d0a
```

### 3.2 含空格/括号 `Ben E. King - Stand By Me (Audio).mp3`（Len=37=`0x25`）

```text
aa55b6032542656e20452e204b696e67202d205374616e64204279204d652028417564696f292e6d70330d0a
```

### 3.3 含撇号 `Elvis Presley - Can't Help Falling In Love (Official Audio).mp3`（Len=63=`0x3F`）

```text
aa55b6033f456c76697320507265736c6579202d2043616e27742048656c702046616c6c696e6720496e204c6f766520284f6666696369616c20417564696f292e6d70330d0a
```

自测方法：发出的 `Uint8List` / `bytes` 的 `.hex()` 必须与上表一致（大小写不限）。

## 4. MagosBack 收到后的行为摘要

1. 在 Notify 缓冲里找 `AA 55`，读出 Op / Target / Len，校验尾 `0D 0A`。
2. `B6` + `03` → 解码歌名 → `_on_music_sync_item`。
3. 规范化：去掉末尾 `.mp3`（大小写不敏感），按规范化名去重。
4. 约 1.2s 静默 → `music_sync_done`，写入 `data.json`（按机位 slot）。

请求设备推列表（中心 → 外设 Write）时 MagosBack 发：

```text
aa55b604000d0a
```

（与「同步开始」同形；Host 收到后应开始 `_reportBgmNames`。）

## 5. 不是列表协议（对照，勿混用）

| 协议 | 帧特征 | 用途 |
|------|--------|------|
| 列表上报 | `B6` / `03` 或空 `04` | 歌名清单 |
| BGM 播放 | `08` / `FF` + 文件名 | 播放一首 |
| BGM 停止 | `08` / `01` … | 停止 |
| BGM 删除 | `08` / `02` + 文件名 | 删除文件 |
| 音乐文件传输 | GATT `0x6020`/`0x6021`，命令帧**无 Target 字节** | 传 MP3 二进制 |

用播放帧或文件传输帧去「读列表」永远对不上。

## 6. Host 发送 checklist

- [ ] `BleCommand.toBytes()`（或等价）产出：`AA 55 | B6 | 03 | len | utf8(name) | 0D 0A`
- [ ] `OpType.robotAbout == 0xB6`，`DevAddr.bgmName == 0x03`
- [ ] 一首歌一帧；帧与帧之间可略延时，降低对端丢 notify 风险
- [ ] 单文件名 UTF-8 长度 ≤ 255
- [ ] 日志打 **hex**，不要 `utf8.decode(整帧)`（否则必然出现 `�U…` 乱码，那是日志问题不是协议坏了）
- [ ] 推荐先发 `aa55b604000d0a`，再循环发各 `0x03` 歌名帧

## 7. App 接收 checklist

- [ ] 按字节缓冲；用 Header/Footer 切完整帧，处理粘包/半包
- [ ] 仅当 `op==0xB6 && target==0x03 && len>0` 时把 Data 当 UTF-8 歌名
- [ ] `target==0x04 && len==0` 时重置列表；勿把 `0x04` 当歌名
- [ ] 累积多帧；静默约 1s+ 后提交 UI / 落盘
- [ ] 忽略 Len=0 的空 `0x03`，不要整次同步作废

### 解析伪代码（App）

```text
buf.append(notify_bytes)
while true:
  i = find AA 55 in buf
  if i < 0: clear or keep tail; break
  drop bytes before i
  if buf.length < 7: wait more; break
  op, target, len = buf[2], buf[3], buf[4]
  need = 5 + len + 2
  if buf.length < need: wait more; break
  if buf[need-2:need] != 0D 0A: drop 1 byte; continue
  data = buf[5:5+len]
  if op==0xB6 and target==0x03 and len>0:
    name = utf8_decode(data)   // 只解码 Data，不是整帧
    append_to_list(name)
  elif op==0xB6 and target==0x04 and len==0:
    reset_list()
  consume need bytes
```

## 8. 已知现场现象对照

| 现象 | 原因 |
|------|------|
| 日志 `Host -> App TX: �U�%Ben E. King...` | 整帧 `utf8.decode`；`U`=`0x55`，``=`0x03`，`%`=`0x25`=长度 37 |
| 能看到歌名字符串但 UI 空 | App 未按 Target/`0x03` 累积，或未等静默结束 |
| MagosBack 报 Invalid footer | 组帧缺少 `0D 0A` |
| 只有部分歌 | notify 过快丢包，或 Len 截断超 255 的长名 |

## 9. 给那边 AI 的最小修复目标

1. Host：保证 `toBytes()` 与第 3 节 hex 一致；日志改 hex。  
2. App：按第 7 节切帧解析 `B6/03`，静默收尾。  
3. 不要改 MagosBack 代码来迁就错误组帧；契约以本文与 `BLE.py` 为准。
