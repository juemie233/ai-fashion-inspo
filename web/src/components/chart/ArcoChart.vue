<script setup lang="ts">
/**
 * 通用图表容器（Arco Design Pro 风格封装）：props 传入 echarts option，
 * 内部统一处理 init / setOption（深监听自动重绘）/ resize / dispose 与加载/空态。
 * 使用方只需提供 option，无需关心 echarts 生命周期。
 */

import { nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import * as echarts from 'echarts/core'
import { BarChart, LineChart, PieChart, GraphChart } from 'echarts/charts'
import { TooltipComponent, LegendComponent, GridComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
import type { EChartsOption } from 'echarts'
import type { ResolvedTheme } from '@/utils/theme'

echarts.use([
  BarChart,
  LineChart,
  PieChart,
  GraphChart,
  TooltipComponent,
  LegendComponent,
  GridComponent,
  CanvasRenderer,
])

/** 图例类型：ECharts option 在主题合并时按「普通对象」处理 */
type ChartOption = Record<string, unknown>

/** 印样台图表色板（与全局 tokens 对齐；消费方未显式配色时生效） */
const CHART_PALETTE_LIGHT = [
  '#2E4B40',
  '#A6402F',
  '#3F6B57',
  '#8A6A2F',
  '#4F534D',
  '#89A895',
  '#C9BBA8',
  '#6B5A6E',
  '#7A5C43',
  '#46606E',
]

/** 深色主题色板：在暗底上提高亮度，避免细线/文字融进背景 */
const CHART_PALETTE_DARK = [
  '#8FB7A2',
  '#E08B76',
  '#7FB39A',
  '#C7A55A',
  '#C2C6BC',
  '#6F9A84',
  '#D8CDBD',
  '#C9A7B4',
  '#C9A47E',
  '#8FB2C1',
]

/** 图表文字/线条的印样台色值（canvas 里不能用 CSS 变量，这里写同值常量） */
const CHART_INK_LIGHT = {
  text: '#1C201E',
  sub: '#4F534D',
  mute: '#686C64',
  line: '#D9D7CD',
  sheet: '#FAF9F4',
  font: "'PingFang SC', 'Microsoft YaHei', system-ui, sans-serif",
}

const CHART_INK_DARK = {
  text: '#E8E6DE',
  sub: '#C2C6BC',
  mute: '#92988D',
  line: '#353C36',
  sheet: '#1A1E1B',
  font: "'PingFang SC', 'Microsoft YaHei', system-ui, sans-serif",
}

/** 消费方 option 里显式写死的浅色 token → 深色主题映射（只替换色值，不动数据） */
const DARK_COLOR_REPLACEMENTS: Record<string, string> = {
  '#1C201E': '#E8E6DE',
  '#4F534D': '#C2C6BC',
  '#686C64': '#92988D',
  '#7A7F78': '#92988D',
  '#D9D7CD': '#353C36',
  '#B9B8AD': '#4A534B',
  '#C3C2B7': '#4A534B',
  '#E1E0D9': '#353C36',
  '#FAF9F4': '#1A1E1B',
  '#2E4B40': '#8FB7A2',
  '#A6402F': '#E08B76',
  '#3F6B57': '#7FB39A',
  '#8A6A2F': '#C7A55A',
  '#5D7A66': '#7FB39A',
  '#8A5F6A': '#C9A7B4',
  '#6B5A6E': '#B8A6BE',
  '#46606E': '#8FB2C1',
  '#7A5C43': '#C9A47E',
  '#89A895': '#9BC0AA',
  '#C9BBA8': '#D8CDBD',
  '#18A058': '#7FB39A',
  '#EEE': '#353C36',
  '#2A78D6': '#8FB2C1',
}

function replaceDarkColors(value: unknown): unknown {
  if (typeof value === 'string') {
    return DARK_COLOR_REPLACEMENTS[value.toUpperCase()] ?? value
  }
  if (Array.isArray(value)) return value.map(replaceDarkColors)
  if (value && typeof value === 'object') {
    return Object.fromEntries(
      Object.entries(value as Record<string, unknown>).map(([key, item]) => [
        key,
        replaceDarkColors(item),
      ]),
    )
  }
  return value
}

/** 在消费方 option 上补印样台默认值（色板/字体/坐标轴/提示框），不覆盖消费方显式设置 */
function applyChartTheme(option: EChartsOption, theme: ResolvedTheme): EChartsOption {
  const ink = theme === 'dark' ? CHART_INK_DARK : CHART_INK_LIGHT
  const palette = theme === 'dark' ? CHART_PALETTE_DARK : CHART_PALETTE_LIGHT
  const prepared = theme === 'dark' ? (replaceDarkColors(option) as EChartsOption) : option
  const base = prepared as ChartOption
  const themed: ChartOption = { ...base }
  if (!themed.color) themed.color = [...palette]
  themed.textStyle = {
    color: ink.sub,
    fontFamily: ink.font,
    ...(base.textStyle as ChartOption | undefined),
  }
  themed.tooltip = {
    backgroundColor: ink.text,
    borderWidth: 0,
    textStyle: { color: ink.sheet, fontSize: 12 },
    ...(base.tooltip as ChartOption | undefined),
  }
  themed.legend = {
    textStyle: { color: ink.mute, fontSize: 12 },
    ...(base.legend as ChartOption | undefined),
  }
  const axisDefaults: ChartOption = {
    axisLine: { lineStyle: { color: ink.line } },
    axisTick: { lineStyle: { color: ink.line } },
    axisLabel: { color: ink.mute, fontSize: 11 },
    splitLine: { lineStyle: { color: ink.line, type: 'dashed' } },
  }
  for (const key of ['xAxis', 'yAxis'] as const) {
    const axis = base[key]
    if (Array.isArray(axis)) {
      themed[key] = axis.map((item) => ({ ...axisDefaults, ...(item as ChartOption) }))
    } else if (axis && typeof axis === 'object') {
      themed[key] = { ...axisDefaults, ...(axis as ChartOption) }
    }
  }
  return themed as EChartsOption
}

const props = withDefaults(
  defineProps<{
    /** ECharts 配置项（深监听，变化时自动重绘；null 时显示空态） */
    option: EChartsOption | null
    /** 图表高度（px） */
    height?: number
    /** 加载态 */
    loading?: boolean
    /** 空态文案（option 为 null 时展示） */
    emptyText?: string
    /** 图表实例就绪回调（用于绑定 echarts 事件，如 graph 图节点点击） */
    onReady?: (chart: echarts.ECharts) => void
  }>(),
  { height: 320, loading: false, emptyText: '暂无数据' },
)

const chartEl = ref<HTMLDivElement | null>(null)
let chart: echarts.ECharts | null = null
let readyFired = false

/** 惰性初始化图表实例（容器挂载后 / 被销毁后重建） */
function ensureChart(): echarts.ECharts | null {
  if (!chartEl.value) return null
  if (!chart || chart.isDisposed()) {
    chart = echarts.init(chartEl.value)
    readyFired = false
  }
  return chart
}

/** 当前渲染主题：监听 html[data-theme]，主题切换后重绘 canvas */
const chartTheme = ref<ResolvedTheme>(
  typeof document !== 'undefined' && document.documentElement.dataset.theme === 'dark'
    ? 'dark'
    : 'light',
)
let themeObserver: MutationObserver | null = null

/** 渲染（notMerge 清空旧数据，避免筛选变化后残留上一份序列）。
 * 需在 nextTick 后执行：option 从 null → 对象时 v-show 容器刚变为可见，
 * 立即 init 会拿到 0 尺寸容器导致图表不可见。 */
function render() {
  if (!props.option) return
  const c = ensureChart()
  if (c) {
    c.setOption(applyChartTheme(props.option, chartTheme.value), true)
    // 实例就绪后通知使用方绑定事件（仅在每次新 init 后触发一次）
    if (!readyFired) {
      readyFired = true
      props.onReady?.(c)
    }
  }
}

watch(
  () => props.option,
  () => {
    nextTick(render)
  },
  { deep: true },
)

watch(chartTheme, () => {
  nextTick(render)
})

function handleResize() {
  chart?.resize()
}

onMounted(() => {
  if (typeof MutationObserver !== 'undefined') {
    themeObserver = new MutationObserver(() => {
      const next = document.documentElement.dataset.theme === 'dark' ? 'dark' : 'light'
      if (next !== chartTheme.value) chartTheme.value = next
    })
    themeObserver.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ['data-theme'],
    })
  }
  render()
  window.addEventListener('resize', handleResize)
})

onBeforeUnmount(() => {
  themeObserver?.disconnect()
  themeObserver = null
  window.removeEventListener('resize', handleResize)
  chart?.dispose()
  chart = null
})
</script>

<template>
  <div class="arco-chart" :style="{ height: `${height}px` }">
    <a-spin :loading="loading" class="arco-chart-spin">
      <!-- v-show 而非 v-if：容器常驻 DOM，保证 init 时实例可绑定且后续尺寸正常 -->
      <div v-show="option" ref="chartEl" class="arco-chart-canvas" />
      <a-empty v-if="!option" :description="emptyText" />
    </a-spin>
  </div>
</template>

<style scoped>
.arco-chart {
  width: 100%;
}
/* a-spin 内部 children 容器高度塌陷：显式撑满，canvas 的 height:100% 才能生效 */
.arco-chart-spin,
.arco-chart :deep(.arco-spin-children) {
  width: 100%;
  height: 100%;
}
.arco-chart-canvas {
  width: 100%;
  height: 100%;
}
</style>
