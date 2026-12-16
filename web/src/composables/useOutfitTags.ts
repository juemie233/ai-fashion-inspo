/** 穿搭大标签：已有标签加载、手动添加、AI 建议与一键入库。 */

import { ref } from 'vue'
import { getApiErrorMessage } from '@/utils/apiError'
import type { Ref } from 'vue'
import { Message } from '@arco-design/web-vue'
import {
  fetchInspiration,
  addTagsToInspiration,
  removeTagFromInspiration,
  suggestOutfitTags,
  type InspirationDetailOut,
  type InspirationTagOut,
} from '@/api/inspirations'
import { fetchTagsGrouped } from '@/api/tags'
import { CATEGORY_LABELS } from '@/constants/tag'
import type { OutfitTagOption } from '@/types/inspiration'

/**
 * 穿搭大标签相关状态与逻辑。
 * @param detail 素材详情 ref（可能为 null），供内部刷新详情数据
 */
export function useOutfitTags(detail: Ref<InspirationDetailOut | null>) {
  const outfitTagOptions = ref<OutfitTagOption[]>([])
  const outfitSelected = ref<string[]>([])
  const outfitAdding = ref(false)
  const aiSuggesting = ref(false)
  const aiSuggestions = ref<string[]>([])
  let suggestSeq = 0

  /** 把后端返回的类别冲突拼成与手动添加一致的警告文案 */
  function categoryMismatchMessage(mismatched: Array<{ name: string; category: string }>): string {
    const detailText = mismatched
      .map((m) => `「${m.name}」（现为${CATEGORY_LABELS[m.category] || m.category}）`)
      .join('、')
    return `${detailText} 已是小标签，不能直接当穿搭大标签（本次未添加）。请换个名字（如「裸足穿搭」），或到「标签管理」把它的类别改成穿搭大标签`
  }

  /** 当前素材的穿搭大标签 */
  function outfitTags(): InspirationTagOut[] {
    if (!detail.value) return []
    return detail.value.tags.filter((t) => t.tag.category === 'outfit')
  }

  /** 刷新详情：仅在用户仍停留在同一素材时写回，防止切换素材后被旧详情覆盖 */
  async function _refreshDetail(id: string) {
    const fresh = await fetchInspiration(id)
    if (detail.value?.id === id) detail.value = fresh
  }

  /** 加载已有大标签作为选择项 */
  async function loadOutfitOptions() {
    try {
      const groups = await fetchTagsGrouped()
      const outfit = groups.find((g) => g.category === 'outfit')
      outfitTagOptions.value = (outfit?.tags || []).map((t) => ({ label: t.name, value: t.name }))
    } catch {
      /* 静默 */
    }
  }

  /** 手动添加大标签（可多选，可从已有标签中选择或输入新建） */
  async function addOutfitTags() {
    if (!detail.value || outfitSelected.value.length === 0) return
    const id = detail.value.id
    outfitAdding.value = true
    try {
      const res = await addTagsToInspiration(id, outfitSelected.value, 'outfit', 'manual')
      outfitSelected.value = []
      // 同名标签已存在且类别不是「穿搭大标签」时，后端只复用不改类别 → 大标签区不会显示。
      // 必须明确告诉用户，否则表现就是「提示成功但打不上」。
      const mismatched = res.category_mismatch ?? []
      if (mismatched.length > 0) {
        Message.warning(categoryMismatchMessage(mismatched))
      } else {
        Message.success('已添加大标签')
      }
      await _refreshDetail(id)
      loadOutfitOptions()
    } catch {
      Message.error('添加失败')
    } finally {
      outfitAdding.value = false
    }
  }

  /** 输入新大标签后按两次回车快速添加：第二次回车（输入框已空且有待添加标签）触发添加 */
  function onOutfitEnter(e: KeyboardEvent) {
    const inputText = (e.target as HTMLInputElement | null)?.value?.trim() ?? ''
    if (inputText === '' && outfitSelected.value.length > 0 && !outfitAdding.value) {
      e.preventDefault()
      e.stopPropagation()
      addOutfitTags()
    }
  }

  /** 删除大标签 */
  async function removeOutfitTag(tagId: number) {
    if (!detail.value) return
    const id = detail.value.id
    try {
      await removeTagFromInspiration(id, tagId)
      await _refreshDetail(id)
      Message.success('已移除大标签')
    } catch {
      Message.error('移除失败')
    }
  }

  /** AI 建议大标签（只建议不入库） */
  async function aiSuggestOutfitTags() {
    if (!detail.value) return
    const id = detail.value.id
    const seq = ++suggestSeq
    aiSuggesting.value = true
    aiSuggestions.value = []
    try {
      const data = await suggestOutfitTags(id)
      // 用户已切到其它素材：旧请求结果不能写进新素材的建议区
      if (seq !== suggestSeq || detail.value?.id !== id) return
      aiSuggestions.value = data.suggestions || []
      if (aiSuggestions.value.length === 0) {
        Message.info('AI 认为该穿搭不够有特色，未给出大标签建议')
      }
    } catch (e) {
      if (seq !== suggestSeq || detail.value?.id !== id) return
      Message.error(getApiErrorMessage(e, 'AI 建议失败'))
    } finally {
      if (seq === suggestSeq) aiSuggesting.value = false
    }
  }

  /** 确认入库某条 AI 建议 */
  async function confirmOutfitTag(name: string) {
    if (!detail.value) return
    const id = detail.value.id
    try {
      const res = await addTagsToInspiration(id, [name], 'outfit', 'ai_generated')
      const mismatched = res.category_mismatch ?? []
      if (mismatched.length > 0) {
        Message.warning(categoryMismatchMessage(mismatched))
      } else {
        aiSuggestions.value = aiSuggestions.value.filter((s) => s !== name)
        Message.success(`已添加「${name}」`)
      }
      await _refreshDetail(id)
    } catch {
      Message.error('添加失败')
    }
  }

  /** 一键确认全部 AI 建议入库 */
  async function confirmAllOutfitTags() {
    if (!detail.value || aiSuggestions.value.length === 0) return
    const id = detail.value.id
    const names = [...aiSuggestions.value]
    try {
      const res = await addTagsToInspiration(id, names, 'outfit', 'ai_generated')
      const mismatched = res.category_mismatch ?? []
      const failedNames = new Set(mismatched.map((m) => m.name))
      if (failedNames.size > 0) {
        Message.warning(categoryMismatchMessage(mismatched))
        // 失败的保留下来（用户可先处理类别冲突再重试），成功的移除
        aiSuggestions.value = aiSuggestions.value.filter((s) => failedNames.has(s))
      } else {
        aiSuggestions.value = []
      }
      await _refreshDetail(id)
      const addedCount = names.length - failedNames.size
      if (failedNames.size === 0) {
        Message.success(`已全部入库 ${names.length} 个大标签`)
      } else if (addedCount > 0) {
        Message.success(`已入库 ${addedCount} 个大标签`)
      }
    } catch {
      Message.error('批量入库失败')
    }
  }

  /** 丢弃某条 AI 建议 */
  function dismissOutfitTag(name: string) {
    aiSuggestions.value = aiSuggestions.value.filter((s) => s !== name)
  }

  return {
    outfitTagOptions,
    outfitSelected,
    outfitAdding,
    aiSuggesting,
    aiSuggestions,
    outfitTags,
    loadOutfitOptions,
    addOutfitTags,
    onOutfitEnter,
    removeOutfitTag,
    aiSuggestOutfitTags,
    confirmOutfitTag,
    confirmAllOutfitTags,
    dismissOutfitTag,
  }
}
