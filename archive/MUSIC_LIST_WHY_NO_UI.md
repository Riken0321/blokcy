# 为什么音乐列表前端是空的？下位机（Flutter Host）要改什么

> 人话短文。详细帧格式见同目录 [`MUSIC_LIST_BLE_PROTOCOL.md`](MUSIC_LIST_BLE_PROTOCOL.md)。  
> 日期：2026-07-31。本仓未改业务代码。

## A. 一句话结论

**Host 日志里已经能看到歌名，说明歌名多半已经发出去了。**  
前面的 `�U�%` 是把整帧二进制当成文字打印造成的乱码，不是「传坏了」。  
Magos **网页前端不读 BLE**，它只读 HTTP `/api/music_data`。  
所以界面空，通常是：① 中心端（MagosBack）没正确收到/解出 `B6/03` 帧并写入 `data.json`；或 ② Host 组帧缺帧尾等硬伤导致上位机丢弃。

## B. 正确链路（文字）

```text
Flutter Host（下位机）TX 歌名帧
    → MagosBack（中心）按字节解 Op=0xB6 / Target=0x03
    → 约 1.2 秒没有新歌名 → 写入 data.json
    → 网页 syncMusicList → GET /api/music_data
    → 音乐面板显示
```

中间任何一环断了，网页都是空的。  
若你看的其实是**手机 App 自己的 UI**，道理一样：中心端必须按字节解 `B6/03`，不能把整帧当字符串。

## C. 对照你贴的三段 Host 代码

### 1）`_reportBgmNames`

- **在干什么**：扫本地 mp3 名，一首歌调一次 `_sendResponse(robotAbout, bgmName, utf8名)`。
- **会不会导致 UI 空**：意图对（一首一帧报歌名）。  
  - 未先发同步开始帧 `B6/04 Len=0`：**一般仍可**，上位机收到第一首 `0x03` 会隐式开同步。  
  - 循环连发过快：**可能**丢 notify（建议帧间略延时）。  
  - 日志末尾空帧：可忽略，不要整次同步作废。

### 2）`_sendResponse`

- **在干什么**：`BleCommand(...).toBytes()` 组帧再 `sendBytes`。
- **会不会导致 UI 空**：**最关键**。  
  - `toBytes()` 必须是：`AA 55` + `0xB6` + `0x03` + `Len` + UTF-8 名 + `0D 0A`。  
  - **若缺 `0D 0A` 帧尾**，MagosBack 会判 footer 非法并丢字节 → 列表进不了 `data.json` → 前端空。  
  - `OpType.robotAbout` 必须是 `0xB6`，`DevAddr.bgmName` 必须是 `0x03`（本仓未见你的常量定义，需你们自己核对）。

### 3）`_sendAsHost`

- **在干什么**：往 TX 特征 notify；并用 `utf8.decode(data, allowMalformed: true)` 打日志。
- **会不会导致 UI 空**：**不会**只因为乱码就不显示。  
  - `utf8.decode(整帧)` **只害日志**（所以出现 `�U�%Ben E. King...`：`U`=`0x55`，``=`0x03`，`%` 常是长度字节）。  
  - 真正要命的是：有没有连上中心、中心有没有订阅 Notify、帧字节对不对。

## D. 下位机必改清单（勾选）

- [ ] 确认 `OpType.robotAbout == 0xB6`，`DevAddr.bgmName == 0x03`
- [ ] 确认 `BleCommand.toBytes()` = `AA 55` + `B6` + `03` + `len` + `utf8(name)` + `0D 0A`
- [ ] 日志改打 **hex**，不要 `utf8.decode(整帧)`
- [ ] 推荐上报前先发一帧：`aa55b604000d0a`（同步开始）
- [ ] 单文件名 UTF-8 长度 ≤ 255
- [ ] 帧与帧之间略延时（例如几十毫秒），降低丢包
- [ ] 确认连的是 MagosBack（或兼容中心），且已打开 Notify
- [ ] 改完后：等约 2 秒，再在网页刷新/同步音乐列表，看 `/api/music_data` 是否有歌

## E. 一个完整 hex 例（`test.mp3`）

```text
aa55b60308746573742e6d70330d0a
```

含义：`AA 55 | B6 | 03 | 08 | test.mp3 | 0D 0A`。  
你们发出的字节 hex 应与此一致（歌名不同则中间 Data/Len 不同，头尾结构不变）。

## F. 不要改这些

- 不要用播放协议 `0x08` 去「报列表」。
- 不要把整帧当字符串解析或显示；只解码 **Data** 段。
- 不要指望网页直接读 Host 的 TX 日志；网页只认 `/api/music_data`。
