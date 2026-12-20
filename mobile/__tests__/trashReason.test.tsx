/** 移入垃圾桶原因弹层：6 个选项与 Web 端一致；未选原因不能确认；重开重置选择。 */

import { fireEvent, render, screen } from '@testing-library/react-native'
import TrashReasonSheet from '../components/TrashReasonSheet'
import { TRASH_REASON_OPTIONS } from '../utils/trashReason'
import { findBareText } from '../test-utils/noBareText'

describe('TrashReasonSheet（删除原因选择）', () => {
  it('渲染 6 个原因选项 + 说明（与 Web 端 TrashReasonModal 一致），无裸字符串', () => {
    const utils = render(
      <TrashReasonSheet visible count={1} onClose={jest.fn()} onConfirm={jest.fn()} />,
    )

    expect(screen.getByText('选择删除原因')).toBeTruthy()
    expect(screen.getByText('将 1 个素材移入垃圾桶（软删除，保留期内可恢复），请选择原因：')).toBeTruthy()
    expect(TRASH_REASON_OPTIONS.map((o) => o.value)).toEqual([
      '质量差',
      '重复',
      '不喜欢',
      '隐私',
      'AI生成',
      '其他',
    ])
    for (const label of ['质量差', '重复', '不喜欢', '隐私', 'AI 生成', '其他']) {
      expect(screen.getByText(label)).toBeTruthy()
    }
    for (const desc of [
      '模糊、截断、构图不佳',
      '与其他素材内容重复',
      '内容无参考价值',
      '包含隐私信息',
      '疑似 AI 生成内容',
      '其他原因',
    ]) {
      expect(screen.getByText(desc)).toBeTruthy()
    }
    expect(findBareText(utils.toJSON())).toEqual([])
  })

  it('未选原因时确认不生效；选中后确认回传对应原因值', () => {
    const onConfirm = jest.fn()
    render(<TrashReasonSheet visible count={2} onClose={jest.fn()} onConfirm={onConfirm} />)

    fireEvent.press(screen.getByTestId('trash-reason-confirm'))
    expect(onConfirm).not.toHaveBeenCalled()

    fireEvent.press(screen.getByTestId('trash-reason-privacy'))
    expect(screen.getByTestId('trash-reason-privacy').props.accessibilityState).toEqual({
      selected: true,
      checked: true,
    })
    fireEvent.press(screen.getByTestId('trash-reason-confirm'))
    expect(onConfirm).toHaveBeenCalledTimes(1)
    expect(onConfirm).toHaveBeenCalledWith('隐私')
  })

  it('「AI 生成」也可手动选（与 Web 端同选项）', () => {
    const onConfirm = jest.fn()
    render(<TrashReasonSheet visible count={1} onClose={jest.fn()} onConfirm={onConfirm} />)

    fireEvent.press(screen.getByTestId('trash-reason-ai'))
    fireEvent.press(screen.getByTestId('trash-reason-confirm'))

    expect(onConfirm).toHaveBeenCalledWith('AI生成')
  })

  it('重新打开会重置选择（上次选的原因不带过来）', () => {
    const onConfirm = jest.fn()
    const { rerender } = render(
      <TrashReasonSheet visible count={1} onClose={jest.fn()} onConfirm={onConfirm} />,
    )

    fireEvent.press(screen.getByTestId('trash-reason-other'))
    rerender(<TrashReasonSheet visible={false} count={1} onClose={jest.fn()} onConfirm={onConfirm} />)
    rerender(<TrashReasonSheet visible count={1} onClose={jest.fn()} onConfirm={onConfirm} />)
    fireEvent.press(screen.getByTestId('trash-reason-confirm'))

    expect(onConfirm).not.toHaveBeenCalled()
  })
})
