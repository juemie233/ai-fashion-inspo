/** 移入垃圾桶原因选择弹层：选项与 Web 端 TrashReasonModal 完全一致（6 项 + 说明）。
 *
 * 用于逐张评审场景（素材随机评分 / 人物优先评分）：点「移入垃圾桶」先选原因，
 * 未选原因时确认按钮不可用；每次打开重置选择。
 */

import { useEffect, useState } from 'react'
import { Pressable, StyleSheet, View } from 'react-native'
import BottomSheet from './ui/BottomSheet'
import AppText from './ui/AppText'
import Button from './ui/Button'
import Icon from './Icon'
import { TRASH_REASON_OPTIONS } from '../utils/trashReason'
import type { TrashReason } from '../services/api'
import { useStyles, useTheme } from '../hooks/useTheme'
import type { Theme } from '../constants/theme'

interface Props {
  visible: boolean
  /** 待移入素材数量（文案展示用） */
  count?: number
  onClose: () => void
  onConfirm: (reason: TrashReason) => void
}

export default function TrashReasonSheet({ visible, count = 1, onClose, onConfirm }: Props) {
  const theme = useTheme()
  const styles = useStyles(makeStyles)
  const [reason, setReason] = useState<TrashReason | null>(null)

  // 每次打开重置选择（与 Web 端 watch(visible) 一致）
  useEffect(() => {
    if (visible) setReason(null)
  }, [visible])

  return (
    <BottomSheet
      visible={visible}
      title="选择删除原因"
      onClose={onClose}
      testID="trash-reason-sheet"
      footer={
        <>
          <Button
            testID="trash-reason-cancel"
            title="取消"
            variant="secondary"
            onPress={onClose}
          />
          <Button
            testID="trash-reason-confirm"
            title="移入垃圾桶"
            onPress={() => {
              if (reason) onConfirm(reason)
            }}
            disabled={!reason}
          />
        </>
      }
    >
      <AppText variant="caption" color="textTertiary" style={styles.intro}>
        将 {count} 个素材移入垃圾桶（软删除，保留期内可恢复），请选择原因：
      </AppText>
      <View style={styles.list}>
        {TRASH_REASON_OPTIONS.map((option) => {
          const active = reason === option.value
          return (
            <Pressable
              key={option.value}
              testID={`trash-reason-${option.key}`}
              onPress={() => setReason(option.value)}
              accessibilityRole="radio"
              accessibilityState={{ selected: active, checked: active }}
              style={({ pressed }) => [styles.option, pressed && styles.pressed]}
            >
              <Icon
                name={active ? 'radio-button-on' : 'radio-button-off'}
                size={theme.icon.md}
                color={active ? theme.color.brandText : theme.color.textTertiary}
              />
              <View style={styles.optionBody}>
                <AppText variant="bodySm" color={active ? 'brandText' : 'textPrimary'}>
                  {option.label}
                </AppText>
                <AppText variant="caption" color="textTertiary">
                  {option.desc}
                </AppText>
              </View>
            </Pressable>
          )
        })}
      </View>
    </BottomSheet>
  )
}

const makeStyles = (t: Theme) =>
  StyleSheet.create({
    intro: { paddingHorizontal: t.space.lg, paddingTop: t.space.xs, paddingBottom: t.space.sm },
    list: { paddingHorizontal: t.space.lg, paddingBottom: t.space.md, gap: t.space.xs },
    option: {
      flexDirection: 'row',
      alignItems: 'center',
      gap: t.space.sm,
      paddingVertical: t.space.sm,
      paddingHorizontal: t.space.sm,
      borderRadius: t.radius.card,
      minHeight: 44,
    },
    pressed: { backgroundColor: t.color.bgSubtle },
    optionBody: { flex: 1, gap: 2 },
  })
