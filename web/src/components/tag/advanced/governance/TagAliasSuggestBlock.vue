<script setup lang="ts">
/** 别名建议：找出「同义但不够相似」的标签对，一键合并并保留旧名为别名，或直接合并。
 *
 * 为什么值得做：AI 打标写入前会先做**别名归一化**（`normalize_tag_name_async`），
 * 所以把「白衬衫 / 白色衬衫」这类变体合并并保留旧名为别名，等于从源头掐掉未来新造
 * 的同义标签。当前数据模型禁止别名与已有标签同名，因此“保留原标签只加别名”不可实现，
 * 按钮文案与提示必须如实说明会合并并迁移素材关联。
 */

import { onMounted } from 'vue'
import { useAliasSuggestions } from '@/composables/useTagGovernance'
import { classifyPair } from '@/utils/tagGovernance'

const { loading, busy, suggestions, pairKey, load, ignore, makeAlias, doMerge } =
  useAliasSuggestions()

onMounted(load)
</script>

<template>
  <div class="alias-block">
    <a-alert type="info" :show-icon="false" style="margin-bottom: 12px">
      这里只列「相似度 0.60~0.75」的<strong>同义变体</strong>：「合并并保留别名」会把右侧标签
      合并进左侧标签、迁移已有素材关联，并保留右侧旧名作为别名，供以后 AI 打标自动归一。
      只迁移关联、不保留别名请用「合并」。
    </a-alert>

    <a-space :size="8" style="margin-bottom: 12px">
      <a-button size="small" :loading="loading" @click="load">重新扫描</a-button>
      <span class="hint">当前 {{ suggestions.length }} 对建议</span>
    </a-space>

    <a-spin :loading="loading" style="display: block">
      <a-empty v-if="!loading && suggestions.length === 0" description="没有同义变体建议" />
      <div v-for="pair in suggestions" :key="pairKey(pair)" class="pair-row">
        <div class="pair-names">
          <a-tag color="arcoblue" size="small">{{ pair.tag_a.name }}</a-tag>
          <span class="similarity">≈ {{ Math.round(pair.similarity * 100) }}%</span>
          <a-tag size="small">{{ pair.tag_b.name }}</a-tag>
          <span class="hint">
            {{ classifyPair(pair.similarity) === 'alias' ? '建议设别名' : '建议合并' }}
          </span>
        </div>
        <a-space :size="6">
          <a-button size="mini" type="primary" :loading="busy" @click="makeAlias(pair)">
            合并并保留别名
          </a-button>
          <a-popconfirm
            :content="`把「${pair.tag_b.name}」合并进「${pair.tag_a.name}」？素材关联会一并指过去。`"
            @ok="doMerge(pair)"
          >
            <a-button size="mini" :loading="busy">合并</a-button>
          </a-popconfirm>
          <a-button size="mini" type="text" @click="ignore(pair)">忽略</a-button>
        </a-space>
      </div>
    </a-spin>
  </div>
</template>

<style scoped>
.alias-block {
  padding: 4px 0;
}
.pair-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 8px 0;
  border-bottom: 1px solid var(--color-border-2);
}
.pair-row:last-child {
  border-bottom: none;
}
.pair-names {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.similarity {
  color: var(--color-text-3);
  font-size: 12px;
}
.hint {
  color: var(--color-text-3);
  font-size: 12px;
}
</style>
