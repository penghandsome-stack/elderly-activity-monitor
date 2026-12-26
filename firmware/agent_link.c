/**
 * agent_link.c —— 见 agent_link.h 说明。
 * 输出 JSON 与电脑端 agents.py / serial_bridge.py / tcp_bridge.py 协议一致。
 */
#include "agent_link.h"
#include <stdio.h>
#include <string.h>
#include <stdlib.h>

/* 把 x10 的整数格式化成一位小数，如 -123 -> "-12.3"，805 -> "80.5" */
static void fmt_x10(char *buf, int16_t v)
{
    int16_t a = (v < 0) ? (int16_t)-v : v;
    sprintf(buf, "%s%d.%d", (v < 0) ? "-" : "", a / 10, a % 10);
}

/* 把 x1e6 的经纬度格式化成六位小数，如 28680000 -> "28.680000" */
static void fmt_e6(char *buf, int32_t v)
{
    int32_t a = (v < 0) ? -v : v;
    sprintf(buf, "%s%ld.%06ld", (v < 0) ? "-" : "",
            (long)(a / 1000000), (long)(a % 1000000));
}

void AgentLink_SendTelemetry(const AgentTelemetry *t)
{
    char pitch[12], roll[12], temp[12], lat[16], lng[16];
    char line[448];

    fmt_x10(pitch, t->pitch_x10);
    fmt_x10(roll, t->roll_x10);
    fmt_x10(temp, t->temp_x10);
    fmt_e6(lat, t->lat_e6);
    fmt_e6(lng, t->lng_e6);

    snprintf(line, sizeof(line),
        "{\"device_id\":\"elderly-001\",\"seq\":%lu,"
        "\"imu\":{\"fall_candidate\":%s,\"fall_flag_orig\":%s,"
        "\"still_seconds\":%u,\"pitch_deg\":%s,\"roll_deg\":%s,"
        "\"motion_intensity\":%u.%02u,\"svm_max_g\":%u.%02u},"
        "\"physio\":{\"valid\":%s,\"hr\":%u,\"spo2\":%u,\"temp_c\":%s},"
        "\"gps\":{\"valid\":%s,\"lat\":%s,\"lng\":%s,\"inside_geofence\":true},"
        "\"sos\":%s,\"user_cancel\":%s}\n",
        (unsigned long)t->seq,
        t->fall_candidate ? "true" : "false",
        t->fall_flag_orig ? "true" : "false",
        t->still_seconds, pitch, roll,
        t->motion_x100 / 100, t->motion_x100 % 100,
        t->svm_max_x100 / 100, t->svm_max_x100 % 100,
        t->physio_valid ? "true" : "false",
        t->heart_rate, t->spo2, temp,
        t->gps_valid ? "true" : "false", lat, lng,
        t->sos ? "true" : "false",
        t->user_cancel ? "true" : "false");

    AgentUartSendString(line);
}

AgentCommand AgentLink_OnCommandLine(const char *line, uint16_t *out_threshold_x100)
{
    if (strstr(line, "\"buzzer\"") != NULL) {
        if (strstr(line, "\"on\"") != NULL)  return AGENT_CMD_BUZZER_ON;
        if (strstr(line, "\"off\"") != NULL) return AGENT_CMD_BUZZER_OFF;
    }
    if (strstr(line, "fall_impact_threshold_g") != NULL && out_threshold_x100 != NULL) {
        const char *p = strchr(line, ':');
        /* 找最后一个冒号后的数值，如 {"cmd":"set_threshold","fall_impact_threshold_g":2.6} */
        const char *last = strrchr(line, ':');
        if (last != NULL) p = last;
        if (p != NULL) {
            /* 不用 atof（浮点库体积大）：手工解析一位小数 */
            int whole = 0, frac = 0, seen_dot = 0;
            for (p++; *p; p++) {
                if (*p >= '0' && *p <= '9') {
                    if (!seen_dot) whole = whole * 10 + (*p - '0');
                    else if (frac < 10) frac = frac * 10 + (*p - '0');
                } else if (*p == '.') {
                    seen_dot = 1;
                } else if (whole > 0) {
                    break;
                }
            }
            if (frac < 10 && seen_dot) frac *= 10;
            *out_threshold_x100 = (uint16_t)(whole * 100 + frac);
            return AGENT_CMD_SET_FALL_THRESHOLD;
        }
    }
    return AGENT_CMD_NONE;
}
