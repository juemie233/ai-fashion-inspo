<script setup lang="ts">
/** 小红书博主自动采集卡片：关注同步、按已关注博主配置定时增量采集。 */

import { computed, h, onMounted, ref } from 'vue'
import { Button, Message, Popconfirm, Switch, Tag } from '@arco-design/web-vue'
import { formatDateTime, renderTimeCell } from '@/utils/format'
import { INTERVAL_OPTIONS, intervalLabel } from '@/composables/useScraperSchedules'
import { useXhsAuthorSchedules } from '@/composables/useXhsAuthorSchedules'
import type { XhsAuthorSchedule } from '@/types/scraper'

const {
  schedules,
  eligibleBloggers,
  loading,
  creating,
  updatingId,
  togglingId,
  runningId,
  deletingId,
  bulkBusy,
  fetchAllBusy,
  syncing,
  syncProgress,
  syncMessage,
  loadSchedules,
  loadEligibleBloggers,
  createSchedule,
  updateSchedule,
  deleteSchedule,
  runNow,
  bulkEnable,
  syncFollowing,
  fetchAllHistory,
} = useXhsAuthorSchedules()

const availableBloggers = computed(() =>
  eligibleBloggers.value.filter((item) => item.can_schedule && !item.has_schedule),
)
const availableBloggerOptions = computed(() =>
  availableBloggers.value.map((item) => ({
    label: item.name,
    value: item.id,
  })),
)

const formBlogger = ref<number | undefined>(undefined)
const formInterval = ref(1440)
const formMaxNotes = ref(30)
const formEnabled = ref(true)

async function onCreate() {
  if (!formBlogger.value) {
    Message.warning('请先选择一位已关注的小红书博主')
    return
  }
  const ok = await createSchedule({
    blogger_id: formBlogger.value,
    interval_minutes: formInterval.value,
    max_notes: formMaxNotes.value,
    enabled: formEnabled.value,
  })
  if (ok) formBlogger.value = undefined
}

async function onToggle(schedule: XhsAuthorSchedule, value: string | number | boolean) {
  await updateSchedule(schedule.id, { enabled: Boolean(value) })
}

async function onSync() {
  await syncFollowing()
}

async function onBulkEnable() {
  await bulkEnable(formInterval.value, formMaxNotes.value)
}

async function onFetchAllHistory() {
  await fetchAllHistory()
}

const showEdit = ref(false)
const editing = ref<XhsAuthorSchedule | null>(null)
const editInterval = ref(1440)
const editMaxNotes = ref(30)

function openEdit(schedule: XhsAuthorSchedule) {
  editing.value = schedule
  editInterval.value = schedule.interval_minutes
  editMaxNotes.value = schedule.max_notes
  showEdit.value = true
}

async function submitEdit() {
  if (!editing.value) return
  const ok = await updateSchedule(editing.value.id, {
    interval_minutes: editInterval.value,
    max_notes: editMaxNotes.value,
  })
  if (ok) showEdit.value = false
}

function getColumns() {
  return [
    {
      title: '博主',
      dataIndex: 'blogger_name',
      width: 200,
      render: ({ record }: { record: unknown }) => {
        const r = record as XhsAuthorSchedule
        return h('span', { title: r.platform_user_id || r.profile_url || '' }, [
          h('span', r.blogger_name),
          h(
            'span',
            { style: { marginLeft: '6px', fontSize: '12px', color: 'var(--ink-3)' } },
            r.platform_user_id ? String(r.platform_user_id).slice(0, 10) : '',
          ),
        ])
      },
    },
    {
      title: '间隔',
      dataIndex: 'interval_minutes',
      width: 110,
      render: ({ record }: { record: unknown }) =>
        intervalLabel((record as XhsAuthorSchedule).interval_minutes),
    },
    {
      title: '每次篇数',
      dataIndex: 'max_notes',
      width: 90,
    },
    {
      title: '启用',
      dataIndex: 'enabled',
      width: 70,
      render: ({ record }: { record: unknown }) => {
        const r = record as XhsAuthorSchedule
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
      render: ({ record }: { record: unknown }) =>
        renderTimeCell(formatDateTime((record as XhsAuthorSchedule).last_run_at)),
    },
    {
      title: '下次到期',
      dataIndex: 'next_run_at',
      width: 160,
      render: ({ record }: { record: unknown }) => {
        const r = record as XhsAuthorSchedule
        return renderTimeCell(r.next_run_at ? formatDateTime(r.next_run_at) : '待执行')
      },
    },
    {
      title: '最近错误',
      dataIndex: 'last_error',
      width: 180,
      ellipsis: true,
      render: ({ record }: { record: unknown }) => {
        const r = record as XhsAuthorSchedule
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
        const r = record as XhsAuthorSchedule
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
              content: '删除后不再自动采集该博主，确定删除？',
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
  await Promise.all([loadSchedules(), loadEligibleBloggers()])
})
</script>

<template>
  <a-card title="小红书博主自动采集" size="small" style="margin-bottom: 16px">
    <div class="xhsas-intro">
      仅对最近一次同步关注列表中的小红书博主生效。点击「同步我的关注列表」可把当前小红书登录账号
      关注的博主幂等登记到博主库；再点「全部开启自动采集」为已关注且有主页/UID 的博主补齐排期。
      定时任务需要调试 Chrome 保持可用并已登录小红书（Chrome 空闲自动关闭时任务会跳过并记录错误）；
      已入库的笔记会跳过详情请求，实现增量采集；同一时间只运行一条小红书采集任务。
      「获取全部历史作品」会串行遍历关注列表中的小红书博主，拉取每人的全部历史 笔记（不再受每博主
      200 篇上限限制），耗时可能很长，且需要已安装 xhshow。
    </div>

    <div class="xhsas-sync">
      <a-button
        type="primary"
        :loading="syncing"
        :disabled="bulkBusy || fetchAllBusy"
        @click="onSync"
      >
        同步我的关注列表
      </a-button>
      <a-button :loading="bulkBusy" :disabled="syncing || fetchAllBusy" @click="onBulkEnable">
        全部开启自动采集
      </a-button>
      <a-popconfirm
        content="将遍历关注列表中的小红书博主并拉取全部历史作品（已入库笔记会跳过），耗时较长且会持续访问小红书，确定开始？"
        @ok="onFetchAllHistory"
      >
        <a-button
          status="warning"
          :loading="fetchAllBusy"
          :disabled="syncing || bulkBusy || !eligibleBloggers.some((item) => item.can_schedule)"
        >
          获取全部历史作品
        </a-button>
      </a-popconfirm>
      <span v-if="syncing || syncMessage" class="xhsas-sync-text">
        {{ syncing ? `正在同步关注列表 ${syncProgress}%…` : syncMessage }}
      </span>
    </div>

    <a-spin :loading="loading" style="display: block">
      <a-form
        :model="{ formBlogger, formInterval, formMaxNotes, formEnabled }"
        layout="inline"
        size="small"
        class="xhsas-form"
      >
        <a-form-item label="博主">
          <a-select
            v-model="formBlogger"
            :options="availableBloggerOptions"
            allow-search
            allow-clear
            placeholder="选择尚未设置排期的已关注小红书博主"
            style="width: 260px"
          />
        </a-form-item>
        <a-form-item label="间隔">
          <a-select v-model="formInterval" :options="INTERVAL_OPTIONS" style="width: 130px" />
        </a-form-item>
        <a-form-item label="每次篇数">
          <a-input-number v-model="formMaxNotes" :min="1" :max="200" style="width: 100px" />
        </a-form-item>
        <a-form-item label="启用">
          <a-switch v-model="formEnabled" />
        </a-form-item>
        <a-button
          type="primary"
          :loading="creating"
          :disabled="!availableBloggers.length"
          @click="onCreate"
        >
          创建排期
        </a-button>
      </a-form>

      <div class="xhsas-count">
        已配置 {{ schedules.length }} 位；可新增
        {{ availableBloggers.length }} 位；已同步关注的小红书博主
        {{ eligibleBloggers.filter((item) => item.can_schedule).length }} 位
      </div>

      <a-table
        v-if="schedules.length"
        :columns="getColumns()"
        :data="schedules"
        :bordered="false"
        :row-key="(r: XhsAuthorSchedule) => String(r.id)"
        size="small"
        :pagination="false"
        :scroll="{ x: 1100 }"
      />
      <a-empty
        v-else
        description="暂无小红书博主自动采集排期 — 可先同步关注列表，再全部开启自动采集"
      />
    </a-spin>

    <a-modal v-model:visible="showEdit" title="编辑小红书博主排期" :footer="false" :width="480">
      <a-form
        :model="{ editInterval, editMaxNotes }"
        label-align="left"
        :label-col-style="{ width: '90px' }"
        size="small"
      >
        <a-form-item label="博主">
          <span>{{ editing?.blogger_name }}</span>
        </a-form-item>
        <a-form-item label="间隔">
          <a-select v-model="editInterval" :options="INTERVAL_OPTIONS" style="width: 140px" />
        </a-form-item>
        <a-form-item label="每次篇数">
          <a-input-number v-model="editMaxNotes" :min="1" :max="200" style="width: 120px" />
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
.xhsas-intro {
  margin-bottom: 12px;
  padding: 8px 10px;
  border-radius: 6px;
  background: var(--color-fill-1);
  color: var(--ink-2);
  font-size: 13px;
  line-height: 1.6;
}
.xhsas-sync {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 10px;
}
.xhsas-sync-text,
.xhsas-count {
  font-size: 12px;
  color: var(--ink-3);
}
.xhsas-form {
  row-gap: 8px;
  margin-bottom: 8px;
}
.xhsas-count {
  margin: 6px 0 10px;
}
</style>
