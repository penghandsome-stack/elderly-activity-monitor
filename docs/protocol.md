# 设备通信协议

## 设计目标

设备端与多智能体系统之间使用“一行一条 JSON”的协议。串口、TCP 和后续 MQTT 通道只负责搬运字符串，不改变字段含义。这样可以先用模拟器验证决策逻辑，再接入真实开发板。

## 上行遥测数据

设备建议每秒发送一帧，并以 `\n` 结尾。

```json
{"device_id":"elderly-001","seq":1024,"ts":1760000000,"imu":{"fall_candidate":true,"still_seconds":6,"pitch_deg":80.0,"motion_intensity":0.0,"svm_max_g":2.8},"physio":{"valid":true,"hr":128,"spo2":93,"temp_c":36.8},"gps":{"valid":true,"lat":28.68,"lng":115.85,"inside_geofence":true},"sos":false,"user_cancel":false}
```

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `device_id` | string | 设备唯一标识，必填 |
| `seq` | integer | 帧序号，每发送一帧递增，必填 |
| `ts` | integer | Unix 时间戳，单位秒 |
| `imu.fall_candidate` | boolean | 板端跌倒初筛结果，不代表最终报警结论 |
| `imu.still_seconds` | number | 冲击或姿态改变后的持续静止时长 |
| `imu.pitch_deg` | number | 俯仰角，单位度 |
| `imu.motion_intensity` | number | 0 到 1 的归一化活动强度 |
| `imu.svm_max_g` | number | 最近一秒合加速度峰值，单位 g |
| `physio.valid` | boolean | 心率、血氧等生理数据是否有效 |
| `physio.hr` | integer | 心率，单位 bpm |
| `physio.spo2` | integer | 血氧饱和度，单位 % |
| `physio.temp_c` | number | 温度探头读数，单位摄氏度，仅作趋势参考 |
| `gps.valid` | boolean | GPS 定位是否有效 |
| `gps.lat` / `gps.lng` | number | 纬度与经度 |
| `gps.inside_geofence` | boolean | 是否位于预设安全区域内 |
| `sos` | boolean | 老人是否主动按下 SOS |
| `user_cancel` | boolean | 老人是否主动取消当前报警 |

## 下行控制指令

### 蜂鸣器

```json
{"cmd":"buzzer","action":"on","duration_s":15,"cancel_window_s":15}
{"cmd":"buzzer","action":"off"}
```

### 调整跌倒冲击阈值

```json
{"cmd":"set_threshold","fall_impact_threshold_g":2.6}
```

阈值调整应设置安全上下限。自动生成的参数建议需要家属或维护人员确认后才能下发，避免系统因一次误报自行放宽报警条件。

## 无效数据处理

- 生理传感器未贴合或读数不可信时，发送 `physio.valid=false`，不要用 0 冒充真实心率或血氧；
- 室内无 GPS 信号时，发送 `gps.valid=false`，不要编造经纬度；
- 缺少 `device_id` 或 `seq` 的数据会被感知采集智能体拒绝；
- 非 JSON 调试日志不应与遥测 JSON 共用同一串口，避免污染协议解析。
