/** 小红书采集（Spider_XHS）：选模式 → 填关键词/链接 → 提交后台任务 → 跳任务详情。
 *
 * 契约：GET /api/spider-xhs/status（环境是否就绪 + 原因）；POST /api/spider-xhs/fetch
 * （mode / query|url / limit 1~200）。真正采集在电脑 worker（Spider_XHS 外部仓库），
 * 手机只做「发起 + 看进度」，与抖音 f2 采集同一形态。
 */

import { useCallback, useEffect, useState } from 'react'
import { Alert, ScrollView, StyleSheet, TextInput, View } from 'react-native'
import { useRouter } from 'expo-router'
import { useSafeAreaInsets } from 'react-native-safe-area-context'
import AppText from '../../components/ui/AppText'
import Button from '../../components/ui/Button'
import Chip from '../../components/ui/Chip'
import { SkeletonList } from '../../components/ui/Skeleton'
import Icon from '../../components/Icon'
import {
  fetchSpiderXhsStatus,
  submitSpiderXhsFetch,
  type SpiderXhsStatus,
} from '../../services/api'
import { apiErrorMessage } from '../../utils/apiError'
import { successFeedback } from '../../utils/haptics'
import {
  buildXhsFetchPayload,
  classifyXhsError,
  XHS_LIMIT_DEFAULT,
  XHS_LIMIT_MAX,
  XHS_MODE_OPTIONS,
  type XhsMode,
} from '../../utils/xhsCollect'
import { useStyles, useTheme } from '../../hooks/useTheme'
import type { Theme } from '../../constants/theme'

export default function XhsScrapeScreen() {
  const router = useRouter()
  const theme = useTheme()
  const styles = useStyles(makeStyles)
  const insets = useSafeAreaInsets()

  const [status, setStatus] = useState<SpiderXhsStatus | null>(null)
  const [statusLoading, setStatusLoading] = useState(true)
  const [statusError, setStatusError] = useState('')
  const [mode, setMode] = useState<XhsMode>('search')
  const [text, setText] = useState('')
  const [limitText, setLimitText] = useState(String(XHS_LIMIT_DEFAULT))
  const [submitting, setSubmitting] = useState(false)

  const loadStatus = useCallback(async () => {
    setStatusLoading(true)
    setStatusError('')
    try {
      setStatus(await fetchSpiderXhsStatus())
    } catch {
      setStatusError('读取采集环境状态失败（后端不可达？）')
    } finally {
      setStatusLoading(false)
    }
  }, [])

  useEffect(() => {
    void loadStatus()
  }, [loadStatus])

  const current = XHS_MODE_OPTIONS.find((m) => m.key === mode) ?? XHS_MODE_OPTIONS[0]

  const handleSubmit = async () => {
    if (submitting) return
    let payload
    try {
      payload = buildXhsFetchPayload(mode, text, limitText)
    } catch (e) {
      Alert.alert('请检查输入', e instanceof Error ? e.message : '输入不合法')
      return
    }
    setSubmitting(true)
    try {
      const result = await submitSpiderXhsFetch(payload)
      successFeedback()
      Alert.alert('已提交', result.message ?? '任务已进入队列，可在任务详情看进度', [
        { text: '留在此页', style: 'cancel' },
        { text: '查看任务', onPress: () => router.replace(`/task/${result.task_id}`) },
      ])
    } catch (e) {
      const detail = apiErrorMessage(e, '提交失败，请稍后重试')
      const info = classifyXhsError(detail)
      Alert.alert(info.title, `${info.hint}\n\n${detail}`)
    } finally {
      setSubmitting(false)
    }
  }

  if (statusLoading && !status) {
    return (
      <View style={styles.container}>
        <SkeletonList rows={4} />
      </View>
    )
  }

  return (
    <ScrollView
      style={styles.container}
      contentContainerStyle={[styles.content, { paddingBottom: insets.bottom + 24 }]}
      keyboardShouldPersistTaps="handled"
    >
      {/* 环境状态 */}
      <View style={styles.statusCard}>
        <View style={styles.statusHeader}>
          <Icon
            name={status?.available ? 'checkmark-circle-outline' : 'warning-outline'}
            size={theme.icon.md}
            color={status?.available ? theme.color.successText : theme.color.warningText}
          />
          <AppText
            variant="bodySm"
            color={status?.available ? 'successText' : 'warningText'}
          >
            {statusError
              ? statusError
              : status?.available
                ? '采集环境就绪'
                : '采集环境未就绪'}
          </AppText>
        </View>
        {!status?.available && status?.reasons?.length
          ? status.reasons.map((reason) => (
              <AppText key={reason} variant="caption" color="dangerText">
                · {reason}
              </AppText>
            ))
          : null}
        {status?.warnings?.length
          ? status.warnings.map((warning) => (
              <AppText key={warning} variant="caption" color="textTertiary">
                · {warning}
              </AppText>
            ))
          : null}
        {statusError ? (
          <Button
            title="重试"
            variant="ghost"
            onPress={() => void loadStatus()}
            testID="xhs-status-retry"
          />
        ) : null}
      </View>

      {/* 模式 */}
      <AppText variant="subtitle" style={styles.sectionTitle}>
        采集方式
      </AppText>
      <View style={styles.chipRow}>
        {XHS_MODE_OPTIONS.map((option) => (
          <Chip
            key={option.key}
            testID={`xhs-mode-${option.key}`}
            label={option.label}
            selected={mode === option.key}
            onPress={() => {
              setMode(option.key)
              // 关键词与链接不通用：切模式时清空输入，避免把关键词当链接提交
              setText('')
            }}
          />
        ))}
      </View>
      <AppText variant="caption" color="textTertiary">
        {current.hint}
      </AppText>

      {/* 输入 */}
      <AppText variant="subtitle" style={styles.sectionTitle}>
        {current.needsQuery ? '关键词' : '链接'}
      </AppText>
      <TextInput
        testID="xhs-input"
        value={text}
        onChangeText={setText}
        placeholder={current.placeholder}
        placeholderTextColor={theme.color.textDisabled}
        style={styles.input}
        autoCapitalize="none"
        autoCorrect={false}
      />

      <AppText variant="subtitle" style={styles.sectionTitle}>
        采集条数（1~{XHS_LIMIT_MAX}）
      </AppText>
      <TextInput
        testID="xhs-limit"
        value={limitText}
        onChangeText={setLimitText}
        placeholder={String(XHS_LIMIT_DEFAULT)}
        placeholderTextColor={theme.color.textDisabled}
        keyboardType="number-pad"
        style={styles.input}
      />

      <View style={styles.noticeRow}>
        <Icon
          name="information-circle-outline"
          size={theme.icon.sm}
          color={theme.color.textTertiary}
        />
        <AppText variant="caption" color="textTertiary" style={styles.noticeText}>
          真正采集在电脑 worker 上执行（需要电脑上的 Spider_XHS 环境与 Cookie）；提交后可到任务详情看进度。
        </AppText>
      </View>

      <Button
        testID="xhs-submit"
        title={submitting ? '提交中…' : '开始采集'}
        onPress={() => void handleSubmit()}
        loading={submitting}
        disabled={text.trim().length === 0}
      />
    </ScrollView>
  )
}

const makeStyles = (t: Theme) =>
  StyleSheet.create({
    container: { flex: 1, backgroundColor: t.color.bgPage },
    content: { padding: t.space.lg, gap: t.space.sm },
    statusCard: {
      backgroundColor: t.color.bgSurface,
      borderRadius: t.radius.card,
      borderWidth: StyleSheet.hairlineWidth,
      borderColor: t.color.divider,
      padding: t.space.md,
      gap: t.space.xs,
    },
    statusHeader: { flexDirection: 'row', alignItems: 'center', gap: t.space.xs },
    sectionTitle: { marginTop: t.space.sm },
    chipRow: { flexDirection: 'row', flexWrap: 'wrap', gap: t.space.sm },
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
    noticeRow: { flexDirection: 'row', gap: t.space.xs, alignItems: 'flex-start' },
    noticeText: { flex: 1 },
  })
