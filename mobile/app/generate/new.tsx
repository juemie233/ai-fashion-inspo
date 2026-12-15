/** 新建出图：选档位 + 写描述 → 提交批次 → 跳候选页看结果。
 *
 * 一期只做**文生图**（t2i）：参考图改款（i2i）需要「从素材库挑参考图」的选择器，
 * 留到下一版；页面上明确说明，避免用户选了档位却不知道去哪加参考图。
 *
 * 校验全部走 `utils/generateForm.ts`（与后端 `create_run` 的规则对齐），页面只负责渲染
 * 与把 Error.message 原样提示——不在这里重复写规则，否则改一处漏一处。
 */

import { useEffect, useState } from 'react'
import {
  ActivityIndicator,
  Alert,
  KeyboardAvoidingView,
  Platform,
  Pressable,
  ScrollView,
  StyleSheet,
  TextInput,
  View,
} from 'react-native'
import { useRouter } from 'expo-router'
import { useSafeAreaInsets } from 'react-native-safe-area-context'
import AppText from '../../components/ui/AppText'
import Button from '../../components/ui/Button'
import Icon from '../../components/Icon'
import { SkeletonList } from '../../components/ui/Skeleton'
import {
  fetchGenerateModelSpecs,
  submitGenerateRun,
  type GenerateLimits,
  type GenerateModelSpec,
} from '../../services/api'
import {
  buildGeneratePayload,
  defaultFormState,
  SIZE_PRESETS,
  type GenerateFormState,
  type SizePresetKey,
} from '../../utils/generateForm'
import { apiErrorMessage } from '../../utils/apiError'
import { successFeedback } from '../../utils/haptics'
import { useStyles, useTheme } from '../../hooks/useTheme'
import type { Theme } from '../../constants/theme'

/** 张数选项（后端上限 max_count 通常 4，这里按 1~4 渲染，超出以 limits 为准） */
const COUNT_OPTIONS = [1, 2, 3, 4]

export default function NewGenerateScreen() {
  const router = useRouter()
  const theme = useTheme()
  const styles = useStyles(makeStyles)
  const insets = useSafeAreaInsets()

  const [models, setModels] = useState<GenerateModelSpec[]>([])
  const [limits, setLimits] = useState<GenerateLimits | null>(null)
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState('')
  /** 重试读取模型目录：失败后给用户一个原地重试入口，而不是空白页 */
  const [reloadKey, setReloadKey] = useState(0)
  const [form, setForm] = useState<GenerateFormState>({
    kind: 't2i',
    modelKey: '',
    prompt: '',
    negative: '',
    sizeKey: 'square',
    count: 1,
    seedText: '',
    referenceIds: [],
  })
  const [submitting, setSubmitting] = useState(false)

  useEffect(() => {
    let alive = true
    void (async () => {
      try {
        const result = await fetchGenerateModelSpecs()
        if (!alive) return
        setModels(result.items)
        setLimits(result.limits)
        setForm((prev) => {
          // 重试只更新档位：用户已填的描述/负向词/尺寸/张数/种子一律保留
          const usableKeys = result.items
            .filter((spec) => (spec.kind || 't2i') === 't2i')
            .map((spec) => spec.key)
          if (usableKeys.includes(prev.modelKey)) return prev
          // 首次加载（modelKey 为空）或原档位已失效：只回填默认档位，其余字段不动
          return { ...prev, modelKey: defaultFormState(result.items).modelKey }
        })
      } catch {
        if (alive) setLoadError('读取模型档位失败，请检查后端服务后重试')
      } finally {
        if (alive) setLoading(false)
      }
    })()
    return () => {
      alive = false
    }
  }, [reloadKey])

  /** 只看文生图档位（一期不做参考图改款） */
  const t2iModels = models.filter((spec) => (spec.kind || 't2i') === 't2i')
  const currentSpec = t2iModels.find((spec) => spec.key === form.modelKey) ?? t2iModels[0] ?? null
  const maxCount = Number(limits?.max_count ?? 4)
  const countOptions = COUNT_OPTIONS.filter((n) => n <= maxCount)
  const estimatedCost =
    typeof currentSpec?.cost_per_image_cny === 'number'
      ? currentSpec.cost_per_image_cny * form.count
      : null

  const handleSubmit = async () => {
    if (submitting) return
    setSubmitting(true)
    try {
      const payload = buildGeneratePayload(form, t2iModels, limits ?? undefined)
      const result = await submitGenerateRun(payload)
      successFeedback()
      router.replace(`/generate/${result.run_id}`)
    } catch (e) {
      // 后端拒绝时 detail 是中文原因（如「文生图不接受参考素材」），优先展示它
      Alert.alert('没能提交', apiErrorMessage(e, '提交失败，请稍后重试'))
    } finally {
      setSubmitting(false)
    }
  }

  if (loading) {
    return (
      <View style={styles.container}>
        <SkeletonList rows={5} />
      </View>
    )
  }

  return (
    <KeyboardAvoidingView
      style={styles.container}
      behavior={Platform.OS === 'ios' ? 'padding' : undefined}
    >
      <ScrollView
        contentContainerStyle={[styles.content, { paddingBottom: insets.bottom + 24 }]}
        keyboardShouldPersistTaps="handled"
      >
        {loadError ? (
          <View style={styles.loadError}>
            <AppText variant="body" color="dangerText">
              {loadError}
            </AppText>
            <Button
              title="重新加载"
              onPress={() => {
                setLoadError('')
                setLoading(true)
                setReloadKey((key) => key + 1)
              }}
            />
          </View>
        ) : null}

        {/* 档位 */}
        <AppText variant="subtitle" style={styles.sectionTitle}>
          模型档位
        </AppText>
        <View style={styles.card}>
          {t2iModels.map((spec) => {
            const active = spec.key === form.modelKey
            const cost =
              typeof spec.cost_per_image_cny === 'number'
                ? `云端 · 约 ¥${spec.cost_per_image_cny}/张`
                : '本机 ComfyUI · 免费'
            return (
              <Pressable
                key={spec.key}
                testID={`gen-model-${spec.key}`}
                onPress={() => setForm((prev) => ({ ...prev, modelKey: spec.key }))}
                accessibilityRole="radio"
                accessibilityState={{ selected: active }}
                style={({ pressed }) => [styles.optionRow, pressed && styles.pressed]}
              >
                <Icon
                  name={active ? 'radio-button-on' : 'radio-button-off'}
                  size={theme.icon.md}
                  color={active ? theme.color.brandText : theme.color.textDisabled}
                />
                <View style={styles.optionBody}>
                  <AppText variant="body" color={active ? 'brandText' : 'textPrimary'}>
                    {spec.label}
                  </AppText>
                  <AppText variant="caption" color="textTertiary">
                    {cost}
                  </AppText>
                </View>
              </Pressable>
            )
          })}
        </View>

        {/* 描述 */}
        <AppText variant="subtitle" style={styles.sectionTitle}>
          画面描述
        </AppText>
        <TextInput
          testID="gen-prompt"
          value={form.prompt}
          onChangeText={(text) => setForm((prev) => ({ ...prev, prompt: text }))}
          placeholder="例：米色风衣配深色西裤的通勤穿搭，全身照，浅灰背景，自然光"
          placeholderTextColor={theme.color.textDisabled}
          multiline
          maxLength={2000}
          style={[styles.input, styles.promptInput]}
          textAlignVertical="top"
        />
        <AppText variant="caption" color="textTertiary" style={styles.hint}>
          {form.prompt.length}/2000 · 描述越具体越稳定
        </AppText>

        <TextInput
          testID="gen-negative"
          value={form.negative}
          onChangeText={(text) => setForm((prev) => ({ ...prev, negative: text }))}
          placeholder="负向描述（可选）：例 模糊、多余手指、文字水印"
          placeholderTextColor={theme.color.textDisabled}
          maxLength={2000}
          style={styles.input}
        />

        {/* 尺寸 */}
        <AppText variant="subtitle" style={styles.sectionTitle}>
          尺寸
        </AppText>
        <View style={styles.chipRow}>
          {SIZE_PRESETS.map((preset) => {
            const active = preset.key === form.sizeKey
            return (
              <Pressable
                key={preset.key}
                testID={`gen-size-${preset.key}`}
                onPress={() =>
                  setForm((prev) => ({ ...prev, sizeKey: preset.key as SizePresetKey }))
                }
                accessibilityRole="radio"
                accessibilityState={{ selected: active }}
                style={[styles.chip, active && styles.chipActive]}
              >
                <AppText variant="caption" color={active ? 'brandText' : 'textSecondary'}>
                  {preset.label}
                </AppText>
              </Pressable>
            )
          })}
        </View>

        {/* 张数 + 种子 */}
        <AppText variant="subtitle" style={styles.sectionTitle}>
          张数
        </AppText>
        <View style={styles.chipRow}>
          {countOptions.map((n) => {
            const active = n === form.count
            return (
              <Pressable
                key={n}
                testID={`gen-count-${n}`}
                onPress={() => setForm((prev) => ({ ...prev, count: n }))}
                accessibilityRole="radio"
                accessibilityState={{ selected: active }}
                style={[styles.chip, active && styles.chipActive]}
              >
                <AppText variant="caption" color={active ? 'brandText' : 'textSecondary'}>
                  {n} 张
                </AppText>
              </Pressable>
            )
          })}
        </View>

        <TextInput
          testID="gen-seed"
          value={form.seedText}
          onChangeText={(text) => setForm((prev) => ({ ...prev, seedText: text }))}
          placeholder="种子（可选，0 = 每次随机；填固定值可复现）"
          placeholderTextColor={theme.color.textDisabled}
          keyboardType="number-pad"
          style={[styles.input, styles.seedInput]}
        />

        <View style={styles.noticeRow}>
          <Icon name="information-circle-outline" size={theme.icon.sm} color={theme.color.textTertiary} />
          <AppText variant="caption" color="textTertiary" style={styles.noticeText}>
            {estimatedCost !== null
              ? `预计花费约 ¥${estimatedCost.toFixed(2)}（云端按张计费）`
              : '在本机 ComfyUI 上生成，不出网；出图期间可以回素材库继续浏览'}
          </AppText>
        </View>
      </ScrollView>

      <View style={[styles.footer, { paddingBottom: insets.bottom + 8 }]}>
        <Button
          testID="gen-submit"
          title={submitting ? '提交中…' : `开始生成 ${form.count} 张`}
          onPress={() => void handleSubmit()}
          loading={submitting}
          disabled={form.prompt.trim().length === 0}
        />
      </View>
    </KeyboardAvoidingView>
  )
}

const makeStyles = (t: Theme) =>
  StyleSheet.create({
    container: { flex: 1, backgroundColor: t.color.bgPage },
    content: { padding: t.space.lg, gap: t.space.sm },
    sectionTitle: { marginTop: t.space.sm },
    card: {
      backgroundColor: t.color.bgSurface,
      borderRadius: t.radius.card,
      borderWidth: StyleSheet.hairlineWidth,
      borderColor: t.color.divider,
      overflow: 'hidden',
    },
    optionRow: {
      flexDirection: 'row',
      alignItems: 'center',
      gap: t.space.sm,
      padding: t.space.md,
      minHeight: 44,
      borderBottomWidth: StyleSheet.hairlineWidth,
      borderBottomColor: t.color.divider,
    },
    optionBody: { flex: 1, gap: 2 },
    pressed: { backgroundColor: t.color.bgSubtle },
    input: {
      backgroundColor: t.color.bgSurface,
      borderRadius: t.radius.card,
      borderWidth: StyleSheet.hairlineWidth,
      borderColor: t.color.divider,
      paddingHorizontal: t.space.md,
      paddingVertical: t.space.sm,
      color: t.color.textPrimary,
      minHeight: 44,
    },
    promptInput: { minHeight: 120 },
    seedInput: { marginTop: t.space.sm },
    hint: { textAlign: 'right' },
    chipRow: { flexDirection: 'row', flexWrap: 'wrap', gap: t.space.sm },
    chip: {
      paddingHorizontal: t.space.md,
      paddingVertical: t.space.xs,
      borderRadius: t.radius.pill,
      borderWidth: StyleSheet.hairlineWidth,
      borderColor: t.color.divider,
      backgroundColor: t.color.bgSurface,
      minHeight: 36,
      justifyContent: 'center',
    },
    chipActive: { borderColor: t.color.brandFill, backgroundColor: t.color.bgSubtle },
    noticeRow: { flexDirection: 'row', gap: t.space.xs, alignItems: 'flex-start' },
    noticeText: { flex: 1 },
    loadError: { gap: t.space.sm, alignItems: 'flex-start' },
    footer: {
      paddingHorizontal: t.space.lg,
      paddingTop: t.space.sm,
      borderTopWidth: StyleSheet.hairlineWidth,
      borderTopColor: t.color.divider,
      backgroundColor: t.color.bgSurface,
    },
  })
