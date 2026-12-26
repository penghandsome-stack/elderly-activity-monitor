/**
 * agent_link.h —— STM32 开发板与多智能体系统的对接层（模板）
 *
 * 作用：把板子已经采集到的数据，每秒组装成一行 JSON 发给电脑上的智能体；
 *       同时解析智能体发回的指令（蜂鸣器开关、阈值调整）。
 *
 * 适配方法（接入现有 STM32 工程时需要完成三处对接）：
 *  1. 实现 AgentUartSendString()：用工程中空闲的 USART 逐字节发送；
 *     若走 ESP8266 TCP，则改为通过 AT 指令发送同一字符串，JSON 内容不变。
 *  2. 在主循环或 1 秒定时任务里，把现有传感器变量填进 AgentTelemetry，
 *     调用 AgentLink_SendTelemetry()。
 *  3. 串口接收中断里按行缓存，收到完整一行后调用 AgentLink_OnCommandLine()，
 *     再根据返回的指令驱动蜂鸣器/更新阈值变量。
 *
 * 注意：STM32F103C8T6 只有 64KB Flash，本模板全程用整数缩放值拼 JSON，
 * 不使用浮点 printf，避免固件体积暴涨。
 */
#ifndef AGENT_LINK_H
#define AGENT_LINK_H

#include <stdint.h>

typedef struct {
    uint32_t seq;              /* 帧序号，每发一帧加 1 */
    /* MPU6050 姿态特征（固件端计算，不要只报一个跌倒标志） */
    int16_t  pitch_x10;        /* 俯仰角 x10，如 805 表示 80.5 度 */
    int16_t  roll_x10;         /* 横滚角 x10 */
    uint16_t svm_max_x100;     /* 最近 1 秒合加速度峰值 x100，单位 g */
    uint16_t motion_x100;      /* 活动强度 0~100，对应智能体协议 0.0~1.0 */
    uint16_t still_seconds;    /* 冲击/倾斜后静止时长，秒 */
    uint8_t  fall_candidate;   /* 板端初筛：冲击或明显倾斜 */
    uint8_t  fall_flag_orig;   /* 原版倾斜判定结果，保留作对比实验 */
    /* MAX30102 + DS18B20 生理数据 */
    uint8_t  physio_valid;     /* 心率血氧是否有效（手指贴合时才有效） */
    uint16_t heart_rate;       /* bpm */
    uint8_t  spo2;             /* % */
    int16_t  temp_x10;         /* 体温 x10，如 366 表示 36.6 摄氏度 */
    /* GY-NEO6MV2 定位 */
    uint8_t  gps_valid;
    int32_t  lat_e6;           /* 纬度 x1e6，如 28680000 表示 28.680000 */
    int32_t  lng_e6;           /* 经度 x1e6 */
    /* 按键事件 */
    uint8_t  sos;              /* S5 紧急求助 */
    uint8_t  user_cancel;      /* 老人主动取消报警 */
} AgentTelemetry;

typedef enum {
    AGENT_CMD_NONE = 0,
    AGENT_CMD_BUZZER_ON,
    AGENT_CMD_BUZZER_OFF,
    AGENT_CMD_SET_FALL_THRESHOLD   /* 阈值在 out_threshold_x100 中，单位 g x100 */
} AgentCommand;

/** 由使用者实现：把字符串通过选定的 USART（或 ESP8266 TCP）发出去。 */
extern void AgentUartSendString(const char *s);

/** 组装并发送一帧 JSON（以 \n 结尾）。建议每 1 秒调用一次。 */
void AgentLink_SendTelemetry(const AgentTelemetry *t);

/** 解析智能体下发的一行 JSON 指令。 */
AgentCommand AgentLink_OnCommandLine(const char *line, uint16_t *out_threshold_x100);

#endif /* AGENT_LINK_H */
