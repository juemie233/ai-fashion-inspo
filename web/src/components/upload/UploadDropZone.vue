<script setup lang="ts">
/** 上传主区域：选择文件、导入文件夹、URL 导入。 */

import { ref } from 'vue'
import { MAX_UPLOAD_QUEUE_SIZE } from '@/constants/upload'

defineProps<{
  /** URL 导入输入框值 */
  urlInput: string
  /** URL 导入请求进行中 */
  urlImporting: boolean
  /** 队列中已有文件（切换主区域紧凑样式） */
  hasQueue: boolean
}>()

const emit = defineEmits<{
  (e: 'update:urlInput', value: string): void
  (e: 'importUrl'): void
  (e: 'filesSelected', files: File[]): void
}>()

// ── 文件选择 ──
const fileInput = ref<HTMLInputElement | null>(null)
const folderInput = ref<HTMLInputElement | null>(null)

function openFilePicker() {
  fileInput.value?.click()
}
function openFolder() {
  folderInput.value?.click()
}

function onFileChange(e: Event) {
  const input = e.target as HTMLInputElement
  const files = Array.from(input.files || [])
  if (files.length > 0) emit('filesSelected', files)
  input.value = ''
}

// ── URL 输入 ──
function onUrlInput(value: string | null) {
  emit('update:urlInput', value ?? '')
}
</script>

<template>
  <div class="upload-zone" :class="{ 'has-queue': hasQueue }">
    <p class="upload-title">上传穿搭素材</p>
    <p class="upload-desc">
      <span class="upload-desc-hover">拖拽文件到此处、Ctrl+V 粘贴、或点击下方按钮</span>
      <span class="upload-desc-touch">点「选择文件」从相册/文件导入，或直接点按钮</span>
    </p>
    <p class="upload-formats">
      JPG / PNG / WebP / GIF / MP4 · 单次最多 {{ MAX_UPLOAD_QUEUE_SIZE }} 个
    </p>

    <div class="upload-actions">
      <a-button type="primary" size="large" @click="openFilePicker">选择文件</a-button>
      <a-button size="large" @click="openFolder">导入文件夹</a-button>
    </div>

    <input
      ref="fileInput"
      type="file"
      multiple
      accept="image/*,video/mp4"
      style="display: none"
      @change="onFileChange"
    />
    <input
      ref="folderInput"
      type="file"
      webkitdirectory
      multiple
      accept="image/*,video/mp4"
      style="display: none"
      @change="onFileChange"
    />

    <!-- URL 导入 -->
    <div class="url-import">
      <a-input
        :model-value="urlInput"
        size="small"
        placeholder="或粘贴图片 URL 导入..."
        allow-clear
        @input="onUrlInput"
        @press-enter="emit('importUrl')"
      />
      <a-button
        size="small"
        :loading="urlImporting"
        @click="emit('importUrl')"
        :disabled="!urlInput.trim()"
      >
        导入
      </a-button>
    </div>
  </div>
</template>

<style scoped>
/* 上传主区域 */
.upload-zone {
  padding: 48px 32px 36px;
  background: var(--sheet);
  border: 2px dashed var(--line-strong);
  border-radius: var(--radius-lg);
  text-align: center;
  transition:
    border-color 0.2s,
    background 0.2s;
}

.upload-zone:hover {
  border-color: var(--pine);
  background: var(--sheet-2);
}

.upload-zone.has-queue {
  padding: 24px 32px 20px;
}

.upload-icon-wrap {
  font-size: 56px;
  margin-bottom: 12px;
}

.upload-title {
  margin: 0 0 6px;
  font-size: 18px;
  font-weight: 600;
  color: var(--ink-2);
}

.upload-desc {
  margin: 0 0 4px;
  font-size: 14px;
  color: var(--ink-3);
}

.upload-desc-touch {
  display: none;
}

@media (hover: none) {
  .upload-desc-hover {
    display: none;
  }

  .upload-desc-touch {
    display: inline;
  }
}

.upload-formats {
  margin: 0 0 20px;
  font-size: 12px;
  color: var(--ink-3);
}

.upload-actions {
  display: flex;
  gap: 12px;
  justify-content: center;
  flex-wrap: wrap;
}

/* URL 导入 */
.url-import {
  display: flex;
  gap: 8px;
  margin-top: 16px;
  max-width: 500px;
  margin-left: auto;
  margin-right: auto;
}

/* ── 印样投递口：一张空白的样张纸，四角裁切标记；不用 emoji 图标与紫色描边 ── */
.upload-zone {
  position: relative;
  padding: 44px 32px 32px;
  background: var(--sheet);
  border: 1px solid var(--line-strong);
  border-radius: 0;
  text-align: left;
}

/* 四角裁切标记：投递口本身就是一张待放样张 */
.upload-zone::before,
.upload-zone::after {
  content: '';
  position: absolute;
  width: 18px;
  height: 18px;
  pointer-events: none;
}

.upload-zone::before {
  top: 10px;
  left: 10px;
  border-top: 1.5px solid var(--ink-3);
  border-left: 1.5px solid var(--ink-3);
}

.upload-zone::after {
  right: 10px;
  bottom: 10px;
  border-right: 1.5px solid var(--ink-3);
  border-bottom: 1.5px solid var(--ink-3);
}

.upload-zone:hover {
  border-color: var(--ink-3);
  background: var(--sheet);
}

.upload-title {
  margin: 0 0 8px;
  font-size: 24px;
  font-weight: 600;
  color: var(--ink);
  line-height: 1.3;
}

.upload-desc {
  margin: 0 0 6px;
  font-size: var(--type-16);
  line-height: 1.8;
  color: var(--ink-2);
  max-width: 34em;
}

.upload-formats {
  font-size: 12px;
  color: var(--ink-3);
  margin-bottom: 20px;
}

.upload-actions {
  display: flex;
  gap: 10px;
  flex-wrap: wrap;
}

.url-import {
  margin-top: 20px;
  padding-top: 16px;
  border-top: 1px solid var(--line);
  display: flex;
  gap: 8px;
  max-width: 560px;
}

.has-queue {
  padding: 28px 24px 24px;
}
</style>
