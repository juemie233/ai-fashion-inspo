<script setup lang="ts">
/** f2 按博主独立排期卡片：按博主配置间隔/日期窗口/启用，独立于全局自动获取。 */

import { computed, h, onMounted, ref } from 'vue'
import { Button, Message, Popconfirm, Switch, Tag } from '@arco-design/web-vue'
import { formatDateTime, renderTimeCell } from '@/utils/format'
import {
  F2_AUTHOR_INTERVAL_OPTIONS,
  f2ScheduleIntervalLabel,
  useF2AuthorSchedules,
} from '@/composables/useF2AuthorSchedules'
import { useF2Import } from '@/composables/useF2Import'
import type { F2AuthorSchedule } from '@/types/scraper'

const { status, f2Authors, authorsLoading, loadStatus, loadAuthors } = useF2Import()
const {
  schedules,
  loading,
  creating,
  updatingId,
  togglingId,
  runningId,
  deletingId,
  loadSchedules,
  createSchedule,
  updateSchedule,
  deleteSchedule,
  runNow,
} = useF2AuthorSchedules()

/** 只允许 f2 用户库里能匹配到已登记博主的账号；schedule 已存在的从下拉中移除。 */
const eligibleAuthors = computed(() => f2Authors.value?.registered ?? [])
const scheduledSecIds = computed(
  () => new Set(schedules.value.map((item) => item.author_sec_user_id)),
)
const availableAuthors = computed(() =>
  eligibleAuthors.value.filter((author) => !scheduledSecIds.value.has(author.sec_user_id)),
)
const availableAuthorOptions = computed(() =>
  availableAuthors.value.map((author) => ({
    label:
      author.blogger_name && author.blogger_name !== author.nickname
        ? `${author.nickname || author.sec_user_id}（${author.blogger_name}）`
        : author.nickname || author.sec_user_id,
    value: author.sec_user_id,
  })),
)

const formAuthor = ref('')
const formInterval = ref(1440)
const formSinceDays = ref<number | undefined>(undefined)
const formEnabled = ref(true)

function sinceDaysLabel(value: number | null): string {
  if (value === null || value === undefined) return '继承全局'
  if (value === 0) return '全历史'
  return `${value} 天`
}

async function onCreate() {
  if (!formAuthor.value) {
    Message.warning('请先选择一位已登记的 f2 博主')
    return
  }
  const ok = await createSchedule({
    author_sec_user_id: formAuthor.value,
    interval_minutes: formInterval.value,
    since_days: formSinceDays.value ?? null,
    enabled: formEnabled.value,
  })
  if (ok) {
    formAuthor.value = ''
    formSinceDays.value = undefined
  }
}

async function onToggle(schedule: F2AuthorSchedule, value: string | number | boolean) {
  await updateSchedule(schedule.id, { enabled: Boolean(value) })
}

// ── 编辑弹窗 ──
const showEdit = ref(false)
const editing = ref<F2AuthorSchedule | null>(null)
const editInterval = ref(1440)
const editSinceDays = ref<number | undefined>(undefined)

function openEdit(schedule: F2AuthorSchedule) {
  editing.value = schedule
  editInterval.value = schedule.interval_minutes
  editSinceDays.value = schedule.since_days === null ? undefined : schedule.since_days
  showEdit.value = true
}

async function submitEdit() {
  if (!editing.value) return
  const ok = await updateSchedule(editing.value.id, {
    interval_minutes: editInterval.value,
    since_days: editSinceDays.value ?? null,
  })
  if (ok) showEdit.value = false
}

function getColumns() {
  return [
    {
      title: '博主（f2 昵称）',
      dataIndex: 'author_name',
      width: 190,
      render: ({ record }: { record: unknown }) => {
        const r = record as F2AuthorSchedule
        return h('span', { title: r.author_sec_user_id }, [
          h('span', r.author_name),
          h(
            'span',
            { style: { marginLeft: '6px', fontSize: '12px', color: 'var(--ink-3)' } },
            `${r.author_sec_user_id.slice(0, 10)}…`,
          ),
        ])
      },
    },
    {
      title: '间隔',
      dataIndex: 'interval_minutes',
      width: 110,
      render: ({ record }: { record: unknown }) => {
        const r = record as F2AuthorSchedule
        return f2ScheduleIntervalLabel(r.interval_minutes)
      },
    },
    {
      title: '日期窗口',
      dataIndex: 'since_days',
      width: 110,
      render: ({ record }: { record: unknown }) => {
        const r = record as F2AuthorSchedule
        return sinceDaysLabel(r.since_days)
      },
    },
    {
      title: '启用',
      dataIndex: 'enabled',
      width: 70,
      render: ({ record }: { record: unknown }) => {
        const r = record as F2AuthorSchedule
        return h(Switch, {
          modelValue: r.enabled,
          size: 'small',
          loading: togglingId.value === r.id,
          onChange: (value: string | number | boolean) => onToggle(r, value),
        })
      },
    },
    {
      title: '上次执行',
      dataIndex: 'last_run_at',
      width: 160,
      render: ({ record }: { record: unknown }) => {
        const r = record as F2AuthorSchedule
        return renderTimeCell(formatDateTime(r.last_run_at))
      },
    },
    {
      title: '下次到期',
      dataIndex: 'next_run_at',
      width: 160,
      render: ({ record }: { record: unknown }) => {
        const r = record as F2AuthorSchedule
        return renderTimeCell(r.next_run_at ? formatDateTime(r.next_run_at) : '待执行')
      },
    },
    {
      title: '最近错误',
      dataIndex: 'last_error',
      width: 160,
      ellipsis: true,
      render: ({ record }: { record: unknown }) => {
        const r = record as F2AuthorSchedule
        return r.last_error
          ? h(Tag, { color: 'red', size: 'small' }, { default: () => r.last_error })
          : '—'
      },
    },
    {
      title: '操作',
      dataIndex: 'actions',
      width: 210,
      render: ({ record }: { record: unknown }) => {
        const r = record as F2AuthorSchedule
        return h('span', { style: { display: 'flex', gap: '4px' } }, [
          h(
            Button,
            {
              size: 'mini',
              type: 'primary',
              loading: runningId.value === r.id,
              onClick: () => runNow(r.id),
            },
            () => '立即执行',
          ),
          h(Button, { size: 'mini', onClick: () => openEdit(r) }, () => '编辑'),
          h(
            Popconfirm,
            {
              content: '删除后该博主会恢复按全局自动获取，确定删除？',
              onOk: () => deleteSchedule(r.id),
            },
            {
              default: () =>
                h(
                  Button,
                  {
                    size: 'mini',
                    status: 'danger',
                    loading: deletingId.value === r.id,
                  },
                  () => '删除',
                ),
            },
          ),
        ])
      },
    },
  ]
}

onMounted(async () => {
  await Promise.all([loadStatus(), loadAuthors(), loadSchedules()])
})
</script>

<template>
  <a-card title="f2 博主独立排期" size="small" style="margin-bottom: 16px">
    <div class="f2s-intro">
      按博主单独设置增量下载频率。已配置独立排期的博主不再进入全局「每日自动获取」，且不受
      全局开关影响；停用后该博主彻底停止自动获取，<b>删除排期后才恢复全局</b>。当前同一时间
      仍只运行一个 f2 任务。未单独配置的博主继续按全局方案运行。
    </div>

    <a-spin :loading="loading || authorsLoading" style="display: block">
      <a-form
        :model="{ formAuthor, formInterval, formSinceDays, formEnabled }"
        layout="inline"
        size="small"
        class="f2s-form"
      >
        <a-form-item label="博主">
          <a-select
            v-model="formAuthor"
            :options="availableAuthorOptions"
            allow-search
            allow-clear
            placeholder="选择尚未设置排期的已登记博主"
            style="width: 260px"
          />
        </a-form-item>
        <a-form-item label="间隔">
          <a-select
            v-model="formInterval"
            :options="F2_AUTHOR_INTERVAL_OPTIONS"
            style="width: 130px"
          />
        </a-form-item>
        <a-form-item label="日期窗口">
          <a-input-number
            v-model="formSinceDays"
            :min="0"
            :max="3650"
            allow-clear
            placeholder="继承全局"
            style="width: 120px"
          />
          <span class="f2s-hint">
            留空=继承（{{ status?.fetch_since_days ?? '—' }} 天）；0=全历史
          </span>
        </a-form-item>
        <a-form-item label="启用">
          <a-switch v-model="formEnabled" />
        </a-form-item>
        <a-button
          type="primary"
          :loading="creating"
          :disabled="!availableAuthors.length"
          @click="onCreate"
        >
          创建排期
        </a-button>
      </a-form>

      <div v-if="!eligibleAuthors.length" class="f2s-empty-hint">
        {{ status?.reason || '暂无可排期的已登记 f2 博主：请先让 f2 认识账号并补全博主资料' }}
      </div>
      <div v-else class="f2s-count">
        已单独配置 {{ schedules.length }} 位；可排期 {{ availableAuthors.length }} 位
      </div>

      <a-table
        v-if="schedules.length"
        :columns="getColumns()"
        :data="schedules"
        :bordered="false"
        :row-key="(r: F2AuthorSchedule) => String(r.id)"
        size="small"
        :pagination="false"
        :scroll="{ x: 1100 }"
      />
      <a-empty v-else description="暂无独立排期 — 未配置的博主仍按全局每日自动获取运行" />
    </a-spin>

    <a-modal v-model:visible="showEdit" title="编辑 f2 博主排期" :footer="false" :width="480">
      <a-form
        :model="{ editInterval, editSinceDays }"
        label-align="left"
        :label-col-style="{ width: '90px' }"
        size="small"
      >
        <a-form-item label="博主">
          <span>{{ editing?.author_name }}</span>
        </a-form-item>
        <a-form-item label="间隔">
          <a-select
            v-model="editInterval"
            :options="F2_AUTHOR_INTERVAL_OPTIONS"
            style="width: 140px"
          />
        </a-form-item>
        <a-form-item label="日期窗口">
          <a-input-number
            v-model="editSinceDays"
            :min="0"
            :max="3650"
            allow-clear
            placeholder="继承全局"
            style="width: 120px"
          />
          <span class="f2s-hint">留空=继承全局；0=全历史</span>
        </a-form-item>
      </a-form>
      <template #footer>
        <a-button size="small" @click="showEdit = false">取消</a-button>
        <a-button size="small" type="primary" :loading="updatingId !== null" @click="submitEdit">
          保存
        </a-button>
      </template>
    </a-modal>
  </a-card>
</template>

<style scoped>
.f2s-intro {
  margin-bottom: 12px;
  padding: 8px 10px;
  border-radius: 6px;
  background: var(--color-fill-1);
  color: var(--ink-2);
  font-size: 13px;
  line-height: 1.6;
}
.f2s-form {
  row-gap: 8px;
  margin-bottom: 8px;
}
.f2s-hint {
  margin-left: 6px;
  font-size: 12px;
  color: var(--ink-3);
}
.f2s-count,
.f2s-empty-hint {
  margin: 6px 0 10px;
  font-size: 12px;
  color: var(--ink-3);
}
</style>
