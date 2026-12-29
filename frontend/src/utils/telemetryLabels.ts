import type { TelemetryReading } from '@/api/types'

export const qualityLabels: Record<TelemetryReading['quality_flag'], string> = {
  ok: '有效', suspect: '可疑', missing: '缺测', drift: '漂移',
}
export const metricLabels: Record<string, string> = {
  air_temperature_c: '气温', displacement_mm: '位移', crack_aperture_mm: '裂缝宽度',
  lake_level_m: '湖泊水位', freeze_thaw_cycles: '冻融循环', new_snow_cm: '新增积雪',
  wind_speed_ms: '风速', snow_water_equivalent_mm: '积雪水当量',
  dam_seepage_turbidity_ntu: '坝体渗流浊度', river_level: '河流水位',
  rain_10min: '10 分钟降雨', debris_level: '沟道泥位',
  precip_mm_h: '小时降水', rain_cumulative_24h: '24 小时降水',
}
export const readingSources: Record<string, string> = {
  simulator: '模拟数据', mqtt: 'MQTT 遥测', weather_api: '气象接口',
  'mqtt:time-missing': '缺少时刻 · 暂用接收时间', 'mqtt:timezone-unknown': '观测时区待核实',
  precip_daily: '降水归档', precip_hourly: '降水归档',
}
