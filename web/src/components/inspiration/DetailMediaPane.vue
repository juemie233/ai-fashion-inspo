<script setup lang="ts">
/** 素材详情页左栏：视频播放（带关键帧条带）/ 图片大图（带裁剪入口）+ 灯箱。
 *
 * 从 DetailView 模板原样抽出（提取式重构，标记与判定逻辑不变）。
 */

import { nextTick, ref, watch } from 'vue'
import type { InspirationDetailOut } from '@/api/inspirations'
import { getFileUrl } from '@/api/inspirations'
import ImageLightbox from '@/components/inspiration/ImageLightbox.vue'
import VideoKeyframes from '@/components/inspiration/VideoKeyframes.vue'

const props = defineProps<{
  /** 素材详情 */
  detail: InspirationDetailOut
  /** 主图地址（预览优先，无法预览回退原图） */
  mainImageSrc: string
  /** 灯箱可切换的图片路径（主图 + 相似推荐） */
  lightboxPaths: string[]
  /** 图片版本号（裁剪/替换后强制刷新缓存） */
  fileVersion: string
  /** 外部请求定位的视频时间点（秒）；来自详情页 ?t= 或分析历史跳转 */
  seekToSeconds?: number | null
}>()

/** 视频元素引用：点击关键帧/帧级标签时定位播放 */
const videoRef = ref<HTMLVideoElement | null>(null)

/** 跳转到视频指定时间点并播放（元数据未就绪时等 loadedmetadata 再定位） */
function seekTo(seconds: number) {
  const video = videoRef.value
  if (!video || !Number.isFinite(seconds) || seconds < 0) return
  const apply = () => {
    video.currentTime = seconds
    void video.play().catch(() => undefined)
  }
  if (video.readyState >= 1) apply()
  else video.addEventListener('loadedmetadata', apply, { once: true })
}

watch(
  () => props.seekToSeconds,
  (seconds) => {
    if (typeof seconds === 'number' && Number.isFinite(seconds) && seconds >= 0) {
      void nextTick(() => seekTo(seconds))
    }
  },
  { immediate: true },
)

/** 灯箱开关（原视图状态，经 v-model 双向绑定） */
const lightboxOpen = defineModel<boolean>('lightboxOpen', { required: true })
/** 裁剪弹窗开关（原视图状态，经 v-model 双向绑定） */
const cropOpen = defineModel<boolean>('cropOpen', { required: true })
</script>

<template>
  <div class="image-section">
    <div v-if="detail.media_type === 'video'" class="main-image-wrap">
      <video
        ref="videoRef"
        :src="getFileUrl(detail.file_path)"
        controls
        playsinline
        class="main-image"
      />
      <!-- 详情页明确展示色情标记，但不再模糊/遮挡内容；模糊只发生在素材库缩略图 -->
      <div v-if="detail.is_pornographic" class="porn-flag">色情图片</div>
      <!-- 关键帧缩略图条带（懒提取，失败时组件内部静默隐藏；点击标签定位视频） -->
      <VideoKeyframes
        :inspiration-id="detail.id"
        :refresh-key="detail.analysis_logs?.length ?? 0"
        @seek="seekTo"
      />
    </div>
    <div v-else class="main-image-wrap">
      <img :src="mainImageSrc" alt="穿搭素材" @click="lightboxOpen = true" class="main-image" />
      <div v-if="detail.is_pornographic" class="porn-flag">色情图片</div>
      <!-- 留版标记：收藏的样张四角出现朱砂裁切标记（与素材网格一致的状态语言） -->
      <div v-if="detail.is_favorite" class="crop-marks" aria-hidden="true" />
      <!-- 裁剪入口：仅图片素材显示（视频缩略图/非图片不显示） -->
      <a-button
        v-if="!detail.deleted_at"
        class="crop-entry-btn"
        size="small"
        @click.stop="cropOpen = true"
        title="裁剪图片（保留中间区域，裁掉上下部分）"
      >
        裁剪
      </a-button>
    </div>

    <!-- 大图灯箱（仅图片，可左右切换到相似推荐图） -->
    <ImageLightbox
      v-if="detail.media_type !== 'video'"
      :show="lightboxOpen"
      :image-paths="lightboxPaths"
      :initial-index="0"
      :image-version="fileVersion"
      @close="lightboxOpen = false"
    />
  </div>
</template>

<style scoped>
/* 左栏样式随标记从 DetailView 迁入：scoped 样式不跨组件生效，留在视图会失效 */
.image-section {
  flex: 1;
  min-width: 0;
}

/* 主图容器：相对定位，供右上角裁剪入口按钮悬浮 */
.main-image-wrap {
  position: relative;
  padding: 12px;
  background: var(--sheet);
  border: 1px solid var(--line);
}

/* 裁剪入口：悬浮在图片右上角，不与图片的点击开灯箱冲突 */
.crop-entry-btn {
  position: absolute;
  top: 20px;
  right: 20px;
  z-index: 2;
  border-radius: 2px;
  background: var(--glass);
  border: 1px solid var(--line-strong);
  box-shadow: none;
}

.main-image {
  width: 100%;
  border-radius: 0;
  cursor: zoom-in;
  object-fit: contain;
  max-height: 85vh;
  max-height: 85dvh;
  background: var(--sheet-2);
}

.porn-flag {
  position: absolute;
  top: 20px;
  left: 20px;
  z-index: 3;
  padding: 2px 8px;
  border: 1px solid var(--seal);
  border-radius: 2px;
  background: var(--glass);
  color: var(--seal);
  font-size: 12px;
  font-weight: 600;
  letter-spacing: 0.08em;
  pointer-events: none;
}

/* 留版裁切标记（与素材卡片同一套状态语言） */
.crop-marks {
  position: absolute;
  inset: 20px;
  pointer-events: none;
  z-index: 2;
  background-image:
    linear-gradient(var(--seal), var(--seal)), linear-gradient(var(--seal), var(--seal)),
    linear-gradient(var(--seal), var(--seal)), linear-gradient(var(--seal), var(--seal)),
    linear-gradient(var(--seal), var(--seal)), linear-gradient(var(--seal), var(--seal)),
    linear-gradient(var(--seal), var(--seal)), linear-gradient(var(--seal), var(--seal));
  background-repeat: no-repeat;
  background-size:
    18px 1.5px,
    1.5px 18px,
    18px 1.5px,
    1.5px 18px,
    18px 1.5px,
    1.5px 18px,
    18px 1.5px,
    1.5px 18px;
  background-position:
    left top,
    left top,
    right top,
    right top,
    left bottom,
    left bottom,
    right bottom,
    right bottom;
}

@media (max-width: 767px) {
  .main-image-wrap {
    padding: 8px;
  }

  .crop-entry-btn {
    top: 14px;
    right: 14px;
  }

  .crop-marks {
    inset: 14px;
  }
}
</style>
