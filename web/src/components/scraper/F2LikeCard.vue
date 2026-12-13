<script setup lang="ts">
/** 抖音「采集我的列表」卡片：点赞（我的喜欢）与收藏（我的收藏）共用。
 *
 * 两种模式同形——f2 拉的都是**登录账号自己**的列表，差别只有 `-M` 取值与产物目录：
 *  - `-M like`（点赞）/ `-M collection`（收藏）：都只有本人可见，所以必须填**你自己**
 *    的主页链接（填一次即写入 .env，之后自动带上，两种模式共用这一个配置）
 *  - **不能靠日期窗口提速**：f2 的点赞/收藏模式根本不读 `-i`（源码实测）。真正能收窄
 *    翻页量的是 `-o/--max-counts`（本卡片的「每次最多翻」），因为 f2 的分页没有
 *    「遇到已下载就停」、每页还要固定等一次 timeout
 *  - 入库完全复用同一条链路：五层判重（内容哈希 / 垃圾桶 / 批次内 / 平台 ID / 参数），
 *    同一作品从主页、喜欢、收藏三条路进来都不会重复；收藏模式还会把本批素材聚合进
 *    「抖音入库自动收藏」下的二级收藏夹（每个抖音收藏夹一个）；结果审查在「抖音采集历史」里
 */

import { computed, onMounted, ref, watch } from 'vue'
import { Message } from '@arco-design/web-vue'
import { IconCheckCircleFill, IconExclamationCircleFill } from '@arco-design/web-vue/es/icon'
import { useF2Import } from '@/composables/useF2Import'
import {
  loadFolderSelection,
  restoreFolderSelection,
  saveFolderSelection,
} from '@/utils/f2CollectSelection'
import F2CookieRefresh from '@/components/scraper/F2CookieRefresh.vue'

const props = withDefaults(
  defineProps<{
    /** 我的列表类型：点赞（我的喜欢）/ 收藏（我的收藏） */
    mode?: 'like' | 'collection'
  }>(),
  { mode: 'like' },
)

const emit = defineEmits<{ (e: 'submitted'): void }>()

/** 文案与字段随模式切换（点赞/收藏的实现完全共用，只有说法不同） */
const isCollect = computed(() => props.mode === 'collection')
const copy = computed(() =>
  isCollect.value
    ? {
        title: '采集我的收藏（抖音收藏列表）',
        button: '采集我的收藏',
        unit: '条收藏',
        listName: '收藏列表',
        speedTip:
          'f2 的收藏分页没有「遇到已下载就停」（POST + 纯 cookie 翻页），每页还固定等一次 ' +
          'timeout，全量时零新增也要空翻几分钟。代价：两次运行之间新增收藏' +
          '超过该条数时会漏，攒了很久没采就填大一点或填 0 全量。按收藏夹下载时，它是' +
          '「每个夹」的上限（每个夹各取最近 N 条）。',
        collectTip:
          '入库后本批素材会按抖音收藏夹归位到「抖音入库自动收藏」下的二级收藏夹，' +
          '不做标签分析（素材为未打标状态）。',
      }
    : {
        title: '采集我的喜欢（抖音点赞）',
        button: '采集我的喜欢',
        unit: '条点赞',
        listName: '点赞列表',
        speedTip:
          'f2 的点赞分页没有「遇到已下载就停」，从最新一路翻到底、每页还固定等一次 ' +
          'timeout，全量时零新增也要空翻几分钟。代价：两次运行之间新增点赞' +
          '超过该条数时会漏，攒了很久没采就填大一点或填 0 全量。',
        collectTip: '入库不做标签分析（素材为未打标状态）。',
      },
)

const {
  status,
  statusLoading,
  submitting,
  likeUserSaving,
  likeMaxSaving,
  collectFolders,
  collectScanning,
  collectRepairing,
  loadStatus,
  scanCollects,
  repairCollects,
  submit,
  submitDetailed,
  setLikeUser,
  setLikeMaxCounts,
} = useF2Import()

/** 「我的主页链接 / sec_user_id」输入框：初始值取后端已保存的配置 */
const likeUser = ref('')

// 用户没动过输入框时才回填（避免轮询把正在输入的内容覆盖掉）
// 用 ref 而不是 `let xxx = false`：后者在脚本里只被赋过 false，模板里的
// `likeUserTouched = true` 会被 ts-plugin 按控制流窄化成字面量 false 而报 2322
const likeUserTouched = ref(false)
watch(
  () => status.value?.like_user,
  (value) => {
    if (likeUserTouched.value || value == null) return
    likeUser.value = value
  },
  { immediate: true },
)

/** 「每次最多翻多少条点赞」：0=全量；初始值取后端已保存的配置 */
const likeMaxCounts = ref(0)

const likeMaxTouched = ref(false)
watch(
  () => status.value?.like_max_counts,
  (value) => {
    if (likeMaxTouched.value || value == null) return
    likeMaxCounts.value = value
  },
  { immediate: true },
)

const savedLikeUser = computed(() => status.value?.like_user ?? '')
const savedLikeMax = computed(() => status.value?.like_max_counts ?? 0)
const dirty = computed(() => likeUser.value.trim() !== savedLikeUser.value)
const maxDirty = computed(() => safeMaxCounts.value !== savedLikeMax.value)

/** 当前模式的可用性与原因（点赞与收藏的前提相同，但字段分开，便于各自提示） */
const available = computed(() =>
  isCollect.value
    ? Boolean(status.value?.collect_available)
    : Boolean(status.value?.like_available),
)
const availabilityReason = computed(() =>
  isCollect.value ? (status.value?.collect_reason ?? '') : (status.value?.like_reason ?? ''),
)
const canSubmit = computed(() => available.value && Boolean(likeUser.value.trim()))

/** 输入非数字/负数时的兜底：按 0（全量）处理，避免把非法值发给后端 */
const safeMaxCounts = computed(() => {
  const n = Number(likeMaxCounts.value)
  return Number.isFinite(n) && n > 0 ? Math.floor(n) : 0
})

onMounted(loadStatus)

async function onSaveUser() {
  const ok = await setLikeUser(likeUser.value.trim())
  if (ok) likeUserTouched.value = false
}

async function onSaveMax() {
  const ok = await setLikeMaxCounts(safeMaxCounts.value)
  if (ok) {
    likeMaxTouched.value = false
    likeMaxCounts.value = safeMaxCounts.value
  }
}

/** 采集选项：入库后自动登记来源作者为穿搭博主并绑定本批素材（默认开，点赞/收藏均生效） */
const registerBloggers = ref(true)

/** 实际下发的开关：与复选框一致（收藏模式 2026-11-27 起也纳入自动登记/绑定） */
const registersBloggers = computed(() => registerBloggers.value)

// ── 「先扫描、后下载」（仅收藏模式）：先列收藏夹，勾掉不要的，再只下勾选的 ──

/** 收藏夹选择弹窗是否打开 */
const folderModalOpen = ref(false)
/** 勾选状态：夹 ID 集合（**扫描后默认全选**，用户取消掉不想要的） */
const checkedFolderIds = ref<string[]>([])
/** 弹窗里那句提示：说明这次勾选是「恢复上次选择」还是「默认全选」 */
const selectionHint = ref('')
/** 全选/全不选用的派生值 */
const allChecked = computed(
  () => folderList.value.length > 0 && checkedFolderIds.value.length === folderList.value.length,
)
const folderList = computed(() => collectFolders.value?.folders ?? [])
/** 勾选的夹数与它们包含的作品数（给按钮与弹窗做量级提示） */
const checkedFolders = computed(() =>
  folderList.value.filter((f) => checkedFolderIds.value.includes(f.id)),
)
const checkedWorks = computed(() =>
  checkedFolders.value.reduce((sum, f) => sum + (f.total || 0), 0),
)
const folderTotalWorks = computed(() =>
  folderList.value.reduce((sum, f) => sum + (f.total || 0), 0),
)

function toggleAllFolders(checked: boolean) {
  checkedFolderIds.value = checked ? folderList.value.map((f) => f.id) : []
}

/** 全选复选框的 change 回调（Arco 的 value 类型是联合类型，这里收窄成布尔） */
function onToggleAll(checked: boolean | (string | number | boolean)[]) {
  toggleAllFolders(Boolean(checked))
}

/** 「先扫描收藏夹」：只读拉清单 → 打开弹窗（**有上次选择就恢复，否则默认全选**） */
async function onScanFolders() {
  // 扫描接口不接收 like_user：先把输入框里的主页链接保存，避免“扫描旧账号、下载新账号”
  if (dirty.value) {
    await onSaveUser()
    if (dirty.value) return
  }
  const data = await scanCollects()
  if (!data) return
  if (!data.folders.length) {
    Message.warning('这个账号下没有收藏夹：可以直接用「一键下载全部收藏」')
    return
  }
  // 记住上次的选择（本地只留最近一次）：夹增删后只恢复仍然存在的那些，
  // 一个都不剩就回退成默认全选——不能凭空勾一个已经没了的夹
  const restored = restoreFolderSelection(
    loadFolderSelection(),
    data.folders.map((f) => f.id),
  )
  checkedFolderIds.value = restored.ids
  selectionHint.value = restored.fromSaved
    ? `已恢复上次的选择（${restored.ids.length} 个夹）${
        restored.staleCount ? `，上次勾的 ${restored.staleCount} 个夹已不存在` : ''
      }；点「全选 / 全不选」可改成全部`
    : '夹默认全选：把不想要的取消勾选即可（这次的选择会被记住）。'
  folderModalOpen.value = true
}

/** 检测收藏夹扫描链路：重点区分 Cookie 失效与账号确实没有收藏夹 */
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

/** 三个提交入口共用的 payload，避免以后加字段只改一处 */
function buildPayload(extra: Record<string, unknown> = {}) {
  return {
    fetch: true,
    like_user: likeUser.value.trim() || undefined,
    register_bloggers: registersBloggers.value,
    like_max_counts: safeMaxCounts.value,
    ...extra,
  }
}

/** 弹窗确认：只下载勾选的收藏夹；返回 false 时 Arco 不关闭弹窗 */
async function onDownloadCheckedFolders(): Promise<boolean> {
  if (!checkedFolderIds.value.length) {
    Message.warning('至少勾选一个收藏夹（不想要的取消勾选即可）')
    return false
  }
  const result = await submitDetailed(
    buildPayload({ mode: 'collection', collect_ids: checkedFolderIds.value }),
  )
  if (!result.taskId) return false
  if (result.reused) {
    // 后端只按任务类型复用：既有任务可能没带这次勾选的夹，不能把选择记成已生效
    Message.warning('已有进行中的采集任务，本次收藏夹选择未生效；请等任务结束后重试')
    return false
  }
  // 只有真的按这个选择下了任务才记：只扫描不下载不该覆盖上次的选择
  saveFolderSelection(checkedFolderIds.value)
  emit('submitted')
  await loadStatus({ silent: true })
  return true
}

/** 收藏模式的「一键下载全部收藏」：平铺收藏列表（含未勾选的所有收藏夹）。
 *  后端默认**拒绝**平铺导入（那正是「只想要 19 个夹却进了 31 个夹」的成因），
 *  只有用户在确认弹窗上确认后，才显式带 allow_all_collect=true。 */
async function onDownloadAllCollects() {
  const taskId = await submit(buildPayload({ mode: 'collection', allow_all_collect: true }))
  if (taskId) {
    emit('submitted')
    await loadStatus({ silent: true })
  }
}

async function onSubmit() {
  const taskId = await submit(
    // 0 = 全量（显式传，表示本次就要全量，别被配置顶掉）
    buildPayload({ mode: props.mode }),
  )
  if (taskId) {
    emit('submitted')
    await loadStatus({ silent: true })
  }
}
</script>

<template>
  <a-card :title="copy.title" size="small" style="margin-bottom: 16px">
    <div class="f2l-row">
      <a-input
        v-model="likeUser"
        placeholder="我的抖音主页链接 或 sec_user_id（如 MS4wLjABAAAA…）"
        allow-clear
        style="max-width: 460px"
        @input="likeUserTouched = true"
      />
      <a-button size="small" :loading="likeUserSaving" :disabled="!dirty" @click="onSaveUser">
        保存
      </a-button>
      <template v-if="isCollect">
        <a-button
          type="primary"
          :loading="collectScanning"
          :disabled="!canSubmit"
          @click="onScanFolders"
        >
          {{ collectScanning ? '正在扫描收藏夹…' : '先扫描收藏夹' }}
        </a-button>
        <a-button :loading="collectRepairing" @click="onRepairCollects"> 检测并修复 </a-button>
        <a-popconfirm
          content="这会下载并入库全部收藏夹的内容（含股票、哲学这类与穿搭无关的夹）。建议改用「先扫描收藏夹」只勾想要的夹 —— 那样未勾选的夹既不会下载，也不会入库。"
          ok-text="仍然全部下载"
          cancel-text="改用勾选"
          @ok="onDownloadAllCollects"
        >
          <a-button :loading="submitting" :disabled="!canSubmit">一键下载全部收藏</a-button>
        </a-popconfirm>
      </template>
      <a-button
        v-else
        type="primary"
        :loading="submitting"
        :disabled="!canSubmit"
        @click="onSubmit"
      >
        {{ copy.button }}
      </a-button>
    </div>

    <div class="f2l-row f2l-row-max">
      <span class="f2l-label">每次最多翻</span>
      <a-input-number
        v-model="likeMaxCounts"
        :min="0"
        :max="100000"
        :step="50"
        :precision="0"
        placeholder="0"
        style="width: 130px"
        @input="likeMaxTouched = true"
      />
      <span class="f2l-unit">{{ copy.unit }}</span>
      <a-button size="small" :loading="likeMaxSaving" :disabled="!maxDirty" @click="onSaveMax">
        保存
      </a-button>
      <span class="f2l-option-tip">
        <b>0 = 全量翻到底</b>（默认）。填 100~200 可把日常增量降到一两页：{{ copy.speedTip }}
      </span>
    </div>

    <div v-if="status" class="f2l-status" :class="available ? 'is-ok' : 'is-bad'">
      <a-spin v-if="statusLoading" :size="12" />
      <IconCheckCircleFill v-if="available" class="f2l-status-icon" />
      <IconExclamationCircleFill v-else class="f2l-status-icon" />
      <span>{{ availabilityReason }}</span>
      <a-button type="text" size="mini" @click="loadStatus()">刷新状态</a-button>
    </div>

    <F2CookieRefresh @refreshed="loadStatus()" />

    <div class="f2l-options">
      <a-checkbox v-model="registerBloggers">同时登记穿搭博主并绑定素材</a-checkbox>
      <span class="f2l-option-tip">
        未登记的来源作者会自动建成抖音博主（标记「自动登记」）并绑定本批素材；
        它们<b>不算已登记博主</b>，所以不会被「一键获取素材」下载——想追踪某个人时，
        去「博主管理」点「纳入追踪」。
      </span>
    </div>

    <div class="f2l-tips">
      <div>
        · {{ copy.listName }}只有本人可见：这里填<b>你自己</b>的主页链接（网页版打开你的主页，地址栏
        <code>user/</code> 后面那段就是 sec_user_id），保存后写入 .env，下次直接用
        <template v-if="isCollect">（与「我的喜欢」共用同一个配置）</template>。
      </div>
      <div>
        · f2 的{{ isCollect ? '收藏' : '点赞' }}模式 <b>根本不读 <code>-i</code></b
        >，且分页没有「遇到已下载就停」——所以提速只能靠上面的 「每次最多翻」；已下载过的文件 f2
        会跳过，入库还有五层判重，重复点击安全。
      </div>
      <div v-if="isCollect">
        · <b>先扫描、后下载</b>：点「先扫描收藏夹」会列出你的收藏夹（名字 + 件数），
        把不想要的（比如「股票」「哲学」这类）取消勾选，再只下勾选的 —— 没被选中的夹
        <b>既不会下载，也不会入库</b>（入库范围同样只看勾选的夹）。
        <b>你的勾选会被本地记住（只留最近一次）</b>，下次扫描自动恢复。
      </div>
      <div v-if="isCollect">
        · 入库后在「收藏合集」页按抖音收藏夹分成二级收藏夹；直接用「一键下载全部收藏」
        则会把所有夹（含不相干的）一次性收进来，所以那个按钮会先弹确认。
      </div>
      <div>· {{ copy.collectTip }}结果浏览与审查在下方「抖音采集历史」里 点「查看结果」。</div>
    </div>

    <a-modal
      v-model:visible="folderModalOpen"
      :title="`选择要下载的收藏夹（共 ${folderList.length} 个）`"
      :ok-loading="submitting"
      ok-text="只下载勾选的"
      cancel-text="取消"
      :width="640"
      :on-before-ok="onDownloadCheckedFolders"
    >
      <div class="f2l-collect-head">
        <a-checkbox
          :model-value="allChecked"
          :indeterminate="checkedFolderIds.length > 0 && !allChecked"
          @change="onToggleAll"
          >全选 / 全不选</a-checkbox
        >
        <span class="f2l-option-tip">
          {{ selectionHint }}
          本次将下载 <b>{{ checkedFolders.length }}</b> / {{ folderList.length }} 个夹，约
          <b>{{ checkedWorks }}</b> / {{ folderTotalWorks }} 件作品。
        </span>
      </div>
      <a-checkbox-group v-model="checkedFolderIds" class="f2l-collect-list">
        <a-checkbox v-for="f in folderList" :key="f.id" :value="f.id">
          {{ f.name || '未命名收藏夹' }}（{{ f.total || 0 }} 件）
        </a-checkbox>
      </a-checkbox-group>
      <div class="f2l-option-tip f2l-collect-foot">
        · 下载落点、命名模板与判重口径都与原来一致；入库后只收<b>勾选的这些夹</b>的作品，
        未勾选的夹即使文件已在硬盘上也不会入库。每个夹最多取「每次最多翻」条（0 = 该夹全量）。
        <br />
        · <b>已入库的作品不会重复下载</b>：素材库里已有的整件跳过、另一个列表目录里
        已有的文件直接复用（省一次下载），但这些作品仍会补进对应的二级收藏夹。
        <br />
        · 不在任何收藏夹里的「未分类收藏」不在这份清单里 —— 需要的话用卡片上的
        「一键下载全部收藏」。
      </div>
    </a-modal>
  </a-card>
</template>

<style scoped>
.f2l-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.f2l-row-max {
  margin-top: 10px;
}
.f2l-label {
  font-size: 13px;
  color: var(--ink-2);
}
.f2l-unit {
  font-size: 13px;
  color: var(--ink-2);
}
.f2l-status {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 10px;
  padding: 8px 10px;
  border-radius: var(--radius-sm);
  background: var(--pine-soft);
  color: var(--jade);
  font-size: 13px;
  flex-wrap: wrap;
}
.f2l-status-icon {
  flex-shrink: 0;
}
.f2l-status.is-bad {
  background: var(--sheet-2);
  color: var(--amber);
}
.f2l-options {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-top: 10px;
  font-size: 13px;
}
.f2l-option-tip {
  font-size: 12px;
  color: var(--ink-3);
  line-height: 1.6;
  flex: 1;
  min-width: 0;
}
.f2l-tips {
  margin-top: 10px;
  color: var(--ink-3);
  font-size: 12px;
  line-height: 1.8;
}
.f2l-tips code {
  padding: 0 3px;
  border-radius: 3px;
  background: var(--sheet-2);
}
.f2l-collect-head {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  margin-bottom: 8px;
}
.f2l-collect-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
  max-height: 320px;
  overflow-y: auto;
  padding: 8px 10px;
  border: 1px solid var(--line);
  border-radius: var(--radius-sm);
}
.f2l-collect-foot {
  margin-top: 10px;
  line-height: 1.8;
}
</style>
