/**
 * Metro 配置：让手机端能引用仓库根的 `shared/types`（`@shared/*`）。
 *
 * 背景：`shared/types` 是前后端共用契约（来源类型 / 标签分类 / 分页响应），
 * Web 端在 `vite.config.ts` 里配了 `@shared` 别名；移动端只配了 `tsconfig.json`
 * 的 paths —— 那只对 tsc 生效，**Metro 打包不认**，于是 `npx expo export` /
 * `assembleRelease` 会在 `constants/labels.ts` 报
 * `Unable to resolve module @shared/types/inspiration`（2026-12-11 构建时发现）。
 *
 * 两件事必须同时做，缺一不可：
 * - `watchFolders`：把 `shared/` 纳入 Metro 监听范围（默认只监听 projectRoot，
 *   目录外的文件即使能解析也会在打包时被拒绝）；
 * - `extraNodeModules`：把 `@shared` 前缀映射到那个目录。
 *
 * 注意：不是 monorepo 的 pnpm workspace，依赖仍装在 `mobile/node_modules`，
 * 所以不需要 `nodeModulesPaths` 之类的额外处理。
 */

const path = require('path')
const { getDefaultConfig } = require('expo/metro-config')

const projectRoot = __dirname
const sharedRoot = path.resolve(projectRoot, '..', 'shared')

const config = getDefaultConfig(projectRoot)

config.watchFolders = [...(config.watchFolders ?? []), sharedRoot]
config.resolver.extraNodeModules = {
  ...(config.resolver.extraNodeModules ?? {}),
  '@shared': sharedRoot,
}

module.exports = config
