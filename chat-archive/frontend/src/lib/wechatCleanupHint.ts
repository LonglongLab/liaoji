/**
 * 「清理微信聊天文件」的本机偏好与轻量定时器（PSU-2.324）。
 */

import { startClock } from "@/lib/clock";

const KEEP_MONTHS_KEY = "chat-archive:wechat-cleanup-keep-months";

/** 「保留最近」记住上次的选择（本机设置，localStorage）；没选过是 3 个月。 */
export function loadKeepMonths(): 1 | 3 | 6 | 12 {
  try {
    const value = Number(localStorage.getItem(KEEP_MONTHS_KEY));
    return value === 1 || value === 6 || value === 12 ? value : 3;
  } catch {
    return 3;
  }
}

export function saveKeepMonths(value: 1 | 3 | 6 | 12): void {
  try {
    localStorage.setItem(KEEP_MONTHS_KEY, String(value));
  } catch {
    // 存不下就下次还是 3 个月，不影响这一次。
  }
}

/**
 * 每隔 `ms` 跑一次，返回停止函数。在 .ts 里而不是组件内联：`.vue` 上 ESLint 的
 * `no-undef` 没配 browser globals（与 `lib/clock.ts` 同一条理由）。
 */
export const every = (onTick: () => void, ms: number): (() => void) =>
  startClock(() => {
    onTick();
  }, ms);
