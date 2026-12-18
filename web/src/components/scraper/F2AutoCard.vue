<script setup lang="ts">
/** 抖音「每日自动获取」设置卡（f2 通道的排期配置）。
 *
 * 与「一键获取素材」同一条链路，区别是**由后端调度循环按间隔自动创建任务**；
 * 到期判定以「最近一次 f2 任务创建时间 + 间隔」为锚（手动跑过一轮也算占用）。
 * 因为本质是「排期」而不是「立刻执行」，这张卡放在「定时采集」页签里。
 */

import { computed, onMounted, ref, watch } from 'vue'
import { Message } from '@arco-design/web-vue'
import apiClient from '@/api/client'
import { useF2Import } from '@/composables/useF2Import'
import { formatDate } from '@/utils/format'
import { getApiErrorMessage } from '@/utils/apiError'
import F2CookieRefresh from '@/components/scraper/F2CookieRefresh.vue'

const {
  status,
  statusLoading,
  autoSaving,
  collectFolders,
  collectScanning,
  collectRepairing,
  loadStatus,
  scanCollects,
  repairCollects,
  setAuto,
} = useF2Import()

const autoEnabled = computed(() => status.value?.auto?.enabled ?? false)
const intervalHours = ref(24)

/** 自动获取的入口：博主主页作品 / 我的喜欢 / 我的收藏（后两者需要「我的主页链接」） */
const autoMode = ref<'post' | 'like' | 'collection'>('post')
/** 自动收藏模式已选的收藏夹 ID */
const autoCollectIds = ref<string[]>([])
/** 用户改了收藏夹但还没点保存：避免切换开关/间隔时被状态回包覆盖 */
const autoCollectsDirty = ref(false)
/** 检测/修复按钮 loading */
const repairing = ref(false)

/** 「我的列表」模式当前是否可用（未配主页链接时禁用并说明原因） */
const personalReady = computed(() => Boolean(status.value?.auto?.like_available))
const personalReason = computed(
  () => status.value?.auto?.like_reason || '需先在「采集我的喜欢 / 收藏」卡片里填写我的主页链接',
)
/** 开关可用性按当前模式判断：post 看 available，个人列表看 like_available */
const autoToggleDisabled = computed(() =>
  autoMode.value === 'post' ? !status.value?.available : !personalReady.value,
)

// 状态回读后同步间隔输入框（用户改前端数字时不会被覆盖：仅值不同才写）
watch(
  () => status.value?.auto?.interval_hours,
  (value) => {
    if (value && value !== intervalHours.value) intervalHours.value = value
  },
  { immediate: true },
)

watch(
  () => status.value?.auto?.mode,
  (value) => {
    if (
      (value === 'post' || value === 'like' || value === 'collection') &&
      value !== autoMode.value
    ) {
      autoMode.value = value
    }
  },
  { immediate: true },
)

watch(
  () => status.value?.auto?.collect_ids,
  (value) => {
    if (autoCollectsDirty.value) return
    if (Array.isArray(value)) autoCollectIds.value = [...value]
  },
  { immediate: true },
)

const autoCollectOptions = computed(() =>
  (collectFolders.value?.folders ?? []).map((folder) => ({
    label: `${folder.name}（${folder.total}）`,
    value: folder.id,
  })),
)

/** 开关：立刻写回后端（含 .env 持久化），失败时回读状态复原开关 */
async function onToggleAuto(value: string | number | boolean) {
  await setAuto({
    enabled: Boolean(value),
    intervalHours: intervalHours.value,
    persist: true,
    mode: autoMode.value,
  })
}

/** 间隔改动：开关处于开启状态时一并生效，关闭时只留作下次开启的默认值 */
async function onIntervalChange(value: number | undefined) {
  if (!value || value === status.value?.auto?.interval_hours) return
  await setAuto({
    enabled: autoEnabled.value,
    intervalHours: value,
    persist: true,
    mode: autoMode.value,
  })
}

/** 入口改动：立刻写回后端（与开关、间隔一并持久化） */
async function onModeChange(value: unknown) {
  // a-select 的 change 值类型很宽（含对象/数组），这里按白名单收敛
  const mode = value === 'like' || value === 'collection' ? value : 'post'
  await setAuto({
    enabled: autoEnabled.value,
    intervalHours: intervalHours.value,
    persist: true,
    mode,
  })
}

/** 扫描收藏夹清单（自动收藏模式选夹用） */
async function onScanAutoCollects() {
  const data = await scanCollects()
  if (!data) return
  if (!data.folders.length) {
    Message.warning('这个账号下没有收藏夹，无法配置自动收藏')
    return
  }
  // 收藏夹可能已在抖音被删除：扫描后清掉 stale ID，避免保存后任务静默空跑
  const validIds = new Set(data.folders.map((folder) => folder.id))
  const staleIds = autoCollectIds.value.filter((id) => !validIds.has(id))
  if (staleIds.length) {
    autoCollectIds.value = autoCollectIds.value.filter((id) => validIds.has(id))
    autoCollectsDirty.value = true
    Message.warning(`已移除 ${staleIds.length} 个不存在的收藏夹，请重新保存`)
  }
}

/** 检测收藏夹扫描链路（Cookie 失效 / 接口异常 / 确实无收藏夹） */
async function onRepairCollects() {
  const diagnosis = await repairCollects()
  if (!diagnosis) return
  if (diagnosis.ok) {
    Message.success(`收藏夹接口正常：检测到 ${diagnosis.folders_count} 个收藏夹`)
    return
  }
  const issues = diagnosis.issues.join('；') || '未知问题'
  const next = diagnosis.next_steps.length ? `；${diagnosis.next_steps.join('；')}` : ''
  Message.warning(`收藏夹检测发现问题：${issues}${next}`)
}

/** 保存自动收藏夹；收藏模式没有选夹时调度器会跳过而不是平铺导入全部 */
async function onSaveAutoCollects() {
  const ok = await setAuto({
    enabled: autoEnabled.value,
    intervalHours: intervalHours.value,
    persist: true,
    mode: 'collection',
    collectIds: autoCollectIds.value,
  })
  if (ok) autoCollectsDirty.value = false
}

/** 一键检测配置漂移并保守修复（非法模式/空夹配置/环境不可用/ .env 漂移） */
async function onRepairAuto() {
  repairing.value = true
  try {
    const { data } = await apiClient.post<{
      ok: boolean
      issues: string[]
      warnings: string[]
      repairs: string[]
    }>('/scraper/f2-auto/repair')
    if (data.issues.length) {
      Message.warning(
        `检测到 ${data.issues.length} 个问题：${data.issues.join('；')}；处理：${data.repairs.join('；')}`,
      )
    } else if ((data.warnings ?? []).length) {
      Message.info(data.warnings.join('；'))
    } else {
      Message.success(data.repairs.join('；') || '自动获取配置正常')
    }
    await loadStatus({ silent: true })
  } catch (e) {
    Message.error(getApiErrorMessage(e, '自动获取检测/修复失败'))
  } finally {
    repairing.value = false
  }
}

/** 「上次运行 / 下次到期」提示：说明自动获取现在的实际行为 */
const autoHint = computed(() => {
  const auto = status.value?.auto
  if (!auto) return ''
  if (!auto.enabled) return '关闭后只有手动点击「一键获取素材 / 采集我的喜欢」时才会获取'
  // 收藏模式调度器会直接跳过（必须手选收藏夹，见后端 maybe_schedule_auto_import）：
  // 这时再说「下次 … 触发」就是骗人，宁可明说它不会跑
  if (auto.mode === 'collection' && !(auto.collect_ids ?? []).length) {
    return '收藏模式尚未选择自动收藏夹：调度循环会跳过，请先扫描并勾选要同步的收藏夹'
  }
  if (auto.mode !== 'post' && !auto.like_available) {
    return `当前「我的列表」模式不可用：${auto.like_reason || '缺少「我的主页链接」'}`
  }
  if (auto.running_task_id) return `已有任务 #${auto.running_task_id} 在执行，本轮不重复触发`
  if (!auto.last_task_at) return '尚无历史任务，调度循环下一轮检查时立即触发'
  const last = `上次 ${formatDate(auto.last_task_at)}`
  return auto.next_due_at ? `${last}，下次 ${formatDate(auto.next_due_at)}` : last
})

onMounted(loadStatus)
</script>

<template>
  <a-card title="抖音每日自动获取（f2 增量下载）" size="small" style="margin-bottom: 16px">
    <a-spin :loading="statusLoading" style="display: block">
      <div class="f2a-row">
        <a-switch
          :model-value="autoEnabled"
          :loading="autoSaving"
          :disabled="autoToggleDisabled"
          @change="onToggleAuto"
        />
        <span class="f2a-label">每日自动获取</span>
        <a-input-number
          v-model="intervalHours"
          :min="1"
          :max="720"
          size="small"
          style="width: 110px"
          @change="onIntervalChange"
        />
        <span class="f2a-tip">小时间隔</span>
        <a-button size="small" :loading="repairing" @click="onRepairAuto">检测并修复</a-button>
      </div>

      <div class="f2a-row f2a-row-mode">
        <span class="f2a-label">获取入口</span>
        <a-select :model-value="autoMode" size="small" style="width: 220px" @change="onModeChange">
          <a-option value="post">已登记博主的主页新作品</a-option>
          <a-option value="like" :disabled="!personalReady">我的喜欢（点赞作品）</a-option>
          <a-option value="collection" :disabled="!personalReady">
            我的收藏（先选同步的收藏夹）
          </a-option>
        </a-select>
        <span v-if="autoMode !== 'post' && !personalReady" class="f2a-tip">
          {{ personalReason }}
        </span>
      </div>

      <div v-if="autoMode === 'collection'" class="f2a-row f2a-row-mode">
        <a-button size="small" :loading="collectScanning" @click="onScanAutoCollects">
          扫描收藏夹
        </a-button>
        <a-button size="small" :loading="collectRepairing" @click="onRepairCollects">
          检测并修复收藏夹
        </a-button>
        <a-select
          v-model="autoCollectIds"
          multiple
          allow-clear
          size="small"
          style="min-width: 260px; max-width: 460px"
          :options="autoCollectOptions"
          placeholder="选择要自动同步的收藏夹"
          @change="autoCollectsDirty = true"
        />
        <a-button size="small" type="primary" @click="onSaveAutoCollects">
          保存自动收藏夹
        </a-button>
        <span class="f2a-tip">
          已选 {{ autoCollectIds.length }} 个；未勾选的夹不会下载、也不会入库
        </span>
      </div>

      <div class="f2a-tip f2a-hint">
        {{ autoHint }}
        <template v-if="autoEnabled">
          ；自动获取依赖 f2 的登录 Cookie，Cookie 失效时任务会失败并在任务中心提示，需重新导入
          Cookie。
        </template>
      </div>

      <div class="f2a-tip">
        「我的喜欢 / 我的收藏」是整份列表翻页（比按博主增量慢得多，且 f2 每页固定等一次
        timeout），开启前建议先在对应卡片里手动跑一次并设好「每次最多翻」；「我的收藏」
        入库后会按抖音收藏夹归位到「抖音入库自动收藏」下的二级收藏夹（一级只当分类、
        不装素材）。收藏模式必须先在下面勾选要同步的收藏夹。
      </div>
      <div class="f2a-tip f2a-hint">
        带独立排期的博主由下方「f2 博主独立排期」管理并优先于全局：它们的频率与启停不受本开关
        影响，也不会进入全局 post 自动获取；停用独立排期即停止该博主自动获取，删除后才恢复全局。
      </div>

      <F2CookieRefresh @refreshed="loadStatus({ silent: true })" />
    </a-spin>
  </a-card>
</template>

<style scoped>
.f2a-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.f2a-row-mode {
  margin-top: 8px;
}
.f2a-label {
  font-size: 13px;
  color: var(--ink);
}
.f2a-tip {
  font-size: 12px;
  color: var(--ink-3);
}
.f2a-hint {
  margin-top: 6px;
  line-height: 1.6;
}
</style>
