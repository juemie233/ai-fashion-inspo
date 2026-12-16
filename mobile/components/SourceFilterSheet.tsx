/** 来源筛选弹层：底部单选（勾选当前项）。
 *
 * 为什么用弹层而不是再加一排胶囊：筛选栏已经挤（1.15× 字体下 6 个胶囊要横滑），
 * 来源有 9 个选项（与 Web 端一致），弹层单选与排序弹层（SortSheet）同款，既省横向空间
 * 又能完整覆盖「AI 生成」等全部来源。
 */

import { Pressable, StyleSheet, View } from 'react-native'
import BottomSheet from './ui/BottomSheet'
import AppText from './ui/AppText'
import Icon from './Icon'
import { SOURCE_FILTER_OPTIONS, type SourceFilterKey } from '../utils/sourceFilter'
import { useStyles, useTheme } from '../hooks/useTheme'
import type { Theme } from '../constants/theme'

interface Props {
  visible: boolean
  value: SourceFilterKey
  onClose: () => void
  onPick: (key: SourceFilterKey) => void
}

export default function SourceFilterSheet({ visible, value, onClose, onPick }: Props) {
  const theme = useTheme()
  const styles = useStyles(makeStyles)

  return (
    <BottomSheet visible={visible} title="按来源筛选" onClose={onClose} testID="source-sheet">
      {SOURCE_FILTER_OPTIONS.map((option) => {
        const active = option.key === value
        return (
          <Pressable
            key={option.key}
            testID={`source-option-${option.key}`}
            onPress={() => onPick(option.key)}
            accessibilityRole="button"
            accessibilityState={{ selected: active }}
            style={({ pressed }) => [styles.row, pressed && styles.pressed]}
          >
            <AppText variant="body" color={active ? 'brandText' : 'textPrimary'}>
              {option.label}
            </AppText>
            {active ? (
              <Icon name="checkmark" size={theme.icon.md} color={theme.color.brandText} />
            ) : (
              <View style={styles.spacer} />
            )}
          </Pressable>
        )
      })}
    </BottomSheet>
  )
}

const makeStyles = (t: Theme) =>
  StyleSheet.create({
    row: {
      minHeight: 52,
      flexDirection: 'row',
      alignItems: 'center',
      justifyContent: 'space-between',
      paddingHorizontal: t.space.lg,
    },
    spacer: { width: t.icon.md },
    pressed: { backgroundColor: t.color.bgSubtle },
  })
