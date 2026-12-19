/** 素材详情页（窄屏）：薄壳，内容在 components/InspirationDetailPanel（宽屏双栏也复用它）。 */

import { useLocalSearchParams } from 'expo-router'
import InspirationDetailPanel from '../../components/InspirationDetailPanel'

export default function DetailScreen() {
  const { id } = useLocalSearchParams<{ id: string }>()
  return <InspirationDetailPanel inspirationId={String(id ?? '')} />
}
