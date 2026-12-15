/** AI 分析相关前端常量（与后端接口上限对齐，避免多处各写一份）。 */

/** 单次批量分析最多处理的素材数（后端 /ai/unanalyzed-ids limit 上限 5000） */
export const MAX_ANALYZE_LIMIT = 5000

/** 分析历史 CSV 导出上限（后端 /ai/history/export 上限 10000 条） */
export const HISTORY_CSV_EXPORT_LIMIT = 10000
