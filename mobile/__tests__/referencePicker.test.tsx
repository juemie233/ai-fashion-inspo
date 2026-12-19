/** E 项：选参考图弹层（i2i）—— 素材加载/过滤视频/上限/确定回传/空选禁用/加载失败。 */

import { fireEvent, render, screen, waitFor } from '@testing-library/react-native'

jest.mock('../services/api', () => {
  const actual = jest.requireActual('../services/api')
  return {
    ...actual,
    fetchInspirationPage: jest.fn(),
  }
})

import ReferencePicker from '../components/ReferencePicker'
import { findBareText } from '../test-utils/noBareText'
import { useInspirationStore } from '../hooks/useInspirations'
import { getFileUrl } from '../services/api'
// eslint-disable-next-line @typescript-eslint/no-var-requires
const api = require('../services/api') as { fetchInspirationPage: jest.Mock }

const BASE = 'http://192.168.1.3:18888'

function makeItem(id: string, over: Record<string, unknown> = {}) {
  return {
    id,
    source_type: 'douyin',
    file_path: `images/${id}.webp`,
    thumbnail_path: `thumbnails/${id}.jpg`,
    media_type: 'image',
    is_favorite: false,
    created_at: '2026-10-01T00:00:00Z',
    tags: [],
    rating: 0,
    ...over,
  }
}

const ITEMS = [
  makeItem('p1'),
  makeItem('p2'),
  makeItem('p3'),
  makeItem('v1', { media_type: 'video' }),
]

beforeEach(() => {
  jest.clearAllMocks()
  useInspirationStore.setState({ apiBaseUrl: BASE })
  api.fetchInspirationPage.mockResolvedValue({ items: ITEMS, total: 4, page: 1, size: 30 })
})

describe('ReferencePicker（选参考图弹层）', () => {
  it('打开加载素材：只列图片（视频不出现），点选切换勾选状态', async () => {
    const utils = render(
      <ReferencePicker visible selected={[]} maxRefs={3} onClose={jest.fn()} onConfirm={jest.fn()} />,
    )

    await waitFor(() => expect(screen.getByTestId('ref-item-p1')).toBeTruthy())
    expect(api.fetchInspirationPage).toHaveBeenCalledWith(1, 30, {}, 'newest')
    expect(screen.getByTestId('ref-item-p2')).toBeTruthy()
    // 视频素材不作为参考图
    expect(screen.queryByTestId('ref-item-v1')).toBeNull()
    expect(screen.getByTestId('ref-item-p1').props.accessibilityState).toEqual({ checked: false })

    fireEvent.press(screen.getByTestId('ref-item-p1'))

    expect(screen.getByTestId('ref-item-p1').props.accessibilityState).toEqual({ checked: true })
    expect(screen.getByText('确定（1 张）')).toBeTruthy()
    expect(findBareText(utils.toJSON())).toEqual([])
  })

  it('超过 maxRefs 后不再选中（到上限不让加）', async () => {
    render(
      <ReferencePicker visible selected={[]} maxRefs={2} onClose={jest.fn()} onConfirm={jest.fn()} />,
    )
    await waitFor(() => expect(screen.getByTestId('ref-item-p1')).toBeTruthy())

    fireEvent.press(screen.getByTestId('ref-item-p1'))
    fireEvent.press(screen.getByTestId('ref-item-p2'))
    fireEvent.press(screen.getByTestId('ref-item-p3'))

    expect(screen.getByTestId('ref-item-p3').props.accessibilityState).toEqual({ checked: false })
    expect(screen.getByText('确定（2 张）')).toBeTruthy()
  })

  it('确定：回传选中 id 与缩略图地址', async () => {
    const onConfirm = jest.fn()
    render(
      <ReferencePicker visible selected={[]} maxRefs={3} onClose={jest.fn()} onConfirm={onConfirm} />,
    )
    await waitFor(() => expect(screen.getByTestId('ref-item-p1')).toBeTruthy())

    fireEvent.press(screen.getByTestId('ref-item-p1'))
    fireEvent.press(screen.getByTestId('ref-item-p2'))
    fireEvent.press(screen.getByTestId('ref-confirm'))

    expect(onConfirm).toHaveBeenCalledTimes(1)
    const [ids, thumbs] = onConfirm.mock.calls[0] as [string[], Record<string, string>]
    expect(ids).toEqual(['p1', 'p2'])
    expect(thumbs.p1).toBe(getFileUrl(BASE, 'thumbnails/p1.jpg'))
    expect(thumbs.p2).toBe(getFileUrl(BASE, 'thumbnails/p2.jpg'))
  })

  it('一张都没选时「确定」禁用（不回调）', async () => {
    const onConfirm = jest.fn()
    render(
      <ReferencePicker visible selected={[]} maxRefs={3} onClose={jest.fn()} onConfirm={onConfirm} />,
    )
    await waitFor(() => expect(screen.getByTestId('ref-item-p1')).toBeTruthy())

    expect(screen.getByText('请先选参考图')).toBeTruthy()
    fireEvent.press(screen.getByTestId('ref-confirm'))
    expect(onConfirm).not.toHaveBeenCalled()
  })

  it('加载失败：显示错误文案不崩溃', async () => {
    api.fetchInspirationPage.mockRejectedValue(new Error('network'))

    render(
      <ReferencePicker visible selected={[]} maxRefs={3} onClose={jest.fn()} onConfirm={jest.fn()} />,
    )

    await waitFor(() => expect(screen.getByText('加载素材失败，请检查网络后重试')).toBeTruthy())
  })

  it('加载失败后点「重试」可恢复', async () => {
    api.fetchInspirationPage.mockRejectedValueOnce(new Error('timeout'))
    render(
      <ReferencePicker visible selected={[]} maxRefs={3} onClose={jest.fn()} onConfirm={jest.fn()} />,
    )

    await waitFor(() =>
      expect(screen.getByText('加载素材失败，请检查网络后重试')).toBeTruthy(),
    )
    fireEvent.press(screen.getByTestId('ref-retry'))

    await waitFor(() => expect(screen.getByTestId('ref-item-p1')).toBeTruthy())
    expect(api.fetchInspirationPage).toHaveBeenCalledTimes(2)
  })

  it('选满 maxRefs 后显示「已选满」提示', async () => {
    render(
      <ReferencePicker visible selected={[]} maxRefs={1} onClose={jest.fn()} onConfirm={jest.fn()} />,
    )
    await waitFor(() => expect(screen.getByTestId('ref-item-p1')).toBeTruthy())

    fireEvent.press(screen.getByTestId('ref-item-p1'))

    expect(screen.getByText('已选满 1 张，取消一张再选其他')).toBeTruthy()
  })
})
