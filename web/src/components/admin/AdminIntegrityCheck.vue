<script setup lang="ts">
/** 数据完整性检查卡片：缺失文件 / 孤立文件检测与清理（可选深度校验大小与 SHA-256）。 */

import type { HashMismatchFile, MissingFile, OrphanFile, SizeMismatchFile } from '@/types/admin'
import type { TableColumnData } from '@arco-design/web-vue'
import { formatBytes, formatSize } from '@/utils/format'

withDefaults(
  defineProps<{
    missingFiles: MissingFile[]
    orphanFiles: OrphanFile[]
    orphanBytes: number
    checking: boolean
    /** 扫描器来源：rust（storage-audit 加速）/ python（回退） */
    scanner?: string
    /** 深度校验（verify_hash=true）检出的文件大小不一致 */
    sizeMismatches?: SizeMismatchFile[]
    /** 深度校验检出的内容 SHA-256 不一致 */
    hashMismatches?: HashMismatchFile[]
    /** 深度校验进行中 */
    verifying?: boolean
    /** 当前展示的结果是否来自一次深度校验 */
    verifyHash?: boolean
  }>(),
  {
    scanner: '',
    sizeMismatches: () => [],
    hashMismatches: () => [],
    verifying: false,
    verifyHash: false,
  },
)

const emit = defineEmits<{
  (e: 'recheck'): void
  (e: 'cleanOrphans'): void
  (e: 'verifyHash'): void
}>()

/** 缺失文件表格列定义（Arco render 的 record 转 MissingFile） */
const missingColumns: TableColumnData[] = [
  { title: '预期文件路径', dataIndex: 'file_path', ellipsis: true, tooltip: true },
  {
    title: '关联素材数',
    dataIndex: 'inspiration_ids',
    width: 100,
    render: ({ record }) => (record as MissingFile).inspiration_ids.length,
  },
]

/** 孤立文件表格列定义（Arco render 的 record 转 OrphanFile） */
const orphanColumns: TableColumnData[] = [
  { title: '文件路径', dataIndex: 'file_path', ellipsis: true, tooltip: true },
  {
    title: '大小',
    dataIndex: 'size_bytes',
    width: 100,
    render: ({ record }) => formatSize((record as OrphanFile).size_bytes),
  },
]

/** 大小不一致表格列（数据库 file_size ↔ 磁盘实际大小） */
const sizeColumns: TableColumnData[] = [
  { title: '文件路径', dataIndex: 'file_path', ellipsis: true, tooltip: true },
  {
    title: '记录大小',
    dataIndex: 'expected_bytes',
    width: 110,
    render: ({ record }) => formatSize((record as SizeMismatchFile).expected_bytes),
  },
  {
    title: '实际大小',
    dataIndex: 'actual_bytes',
    width: 110,
    render: ({ record }) => formatSize((record as SizeMismatchFile).actual_bytes),
  },
  {
    title: '关联素材数',
    dataIndex: 'inspiration_ids',
    width: 100,
    render: ({ record }) => (record as SizeMismatchFile).inspiration_ids.length,
  },
]

/** 内容哈希不一致表格列（数据库 content_hash ↔ 磁盘 SHA-256） */
const hashColumns: TableColumnData[] = [
  { title: '文件路径', dataIndex: 'file_path', ellipsis: true, tooltip: true },
  { title: '记录 SHA-256', dataIndex: 'expected', ellipsis: true, tooltip: true },
  { title: '实际 SHA-256', dataIndex: 'actual', ellipsis: true, tooltip: true },
  {
    title: '关联素材数',
    dataIndex: 'inspiration_ids',
    width: 100,
    render: ({ record }) => (record as HashMismatchFile).inspiration_ids.length,
  },
]
</script>

<template>
  <a-card title="数据完整性检查" size="small" style="margin-bottom: 24px">
    <template #extra>
      <a-space>
        <a-tag v-if="scanner" size="small" :color="scanner === 'rust' ? 'green' : 'gray'">
          {{ scanner === 'rust' ? 'Rust 加速' : 'Python 扫描' }}
        </a-tag>
        <a-tag v-if="verifyHash" size="small" color="arcoblue">已深度校验</a-tag>
        <a-button size="small" :loading="checking" @click="emit('recheck')"> 重新检查 </a-button>
        <a-popconfirm
          content="深度校验会读取全库素材文件并比对大小与 SHA-256，耗时较长（可能数分钟），确定继续？"
          @ok="emit('verifyHash')"
        >
          <a-button size="small" :loading="verifying"> 深度校验 </a-button>
        </a-popconfirm>
        <a-popconfirm
          v-if="orphanFiles.length > 0"
          :content="`确定删除所有 ${orphanFiles.length} 个孤立文件？释放约 ${formatBytes(orphanBytes)}。此操作不可撤销。`"
          @ok="emit('cleanOrphans')"
        >
          <a-button size="small" type="outline" status="danger">
            清理孤立文件 ({{ orphanFiles.length }})
          </a-button>
        </a-popconfirm>
      </a-space>
    </template>

    <!-- 缺失文件 -->
    <div v-if="missingFiles.length > 0" style="margin-bottom: 16px">
      <h4 style="color: var(--seal); margin: 0 0 8px">
        缺失文件 ({{ missingFiles.length }}) — 数据库有记录但文件不存在
      </h4>
      <a-table
        :columns="missingColumns"
        :data="missingFiles.slice(0, 50)"
        :bordered="false"
        size="small"
        :max-height="300"
        :pagination="false"
      />
    </div>

    <!-- 孤立文件 -->
    <div v-if="orphanFiles.length > 0" style="margin-bottom: 16px">
      <h4 style="color: var(--amber); margin: 0 0 8px">
        孤立文件 ({{ orphanFiles.length }}) — 磁盘有文件但数据库无记录 · 共
        {{ formatBytes(orphanBytes) }}
      </h4>
      <a-table
        :columns="orphanColumns"
        :data="orphanFiles.slice(0, 50)"
        :bordered="false"
        size="small"
        :max-height="300"
        :pagination="false"
      />
    </div>

    <!-- 深度校验：文件大小不一致 -->
    <div v-if="sizeMismatches.length > 0" style="margin-bottom: 16px">
      <h4 style="color: var(--seal); margin: 0 0 8px">
        大小不一致 ({{ sizeMismatches.length }}) — 数据库记录大小与磁盘实际字节数不同
      </h4>
      <a-table
        :columns="sizeColumns"
        :data="sizeMismatches.slice(0, 50)"
        :bordered="false"
        size="small"
        :max-height="300"
        :pagination="false"
      />
    </div>

    <!-- 深度校验：内容 SHA-256 不一致 -->
    <div v-if="hashMismatches.length > 0">
      <h4 style="color: var(--seal); margin: 0 0 8px">
        内容哈希不一致 ({{ hashMismatches.length }}) — 文件内容与数据库 SHA-256
        不符（疑似损坏/被改写）
      </h4>
      <a-table
        :columns="hashColumns"
        :data="hashMismatches.slice(0, 50)"
        :bordered="false"
        size="small"
        :max-height="300"
        :pagination="false"
      />
    </div>

    <a-empty
      v-if="
        missingFiles.length === 0 &&
        orphanFiles.length === 0 &&
        sizeMismatches.length === 0 &&
        hashMismatches.length === 0 &&
        !checking &&
        !verifying
      "
      :description="
        verifyHash
          ? '深度校验通过，未发现缺失、孤立或大小/哈希不一致文件'
          : '数据完整，未发现缺失或孤立文件'
      "
    />
  </a-card>
</template>
