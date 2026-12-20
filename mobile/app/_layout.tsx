/** 根布局：配置 Expo Router 导航栈 + 主题。
 *
 * 图标说明：图标统一走 `components/Icon.tsx`（直接用内嵌字体渲染字形），
 * 不要再用 `<Ionicons>` —— 它会因 `Font.isLoaded('ionicons')` 判假而渲染空文本，
 * 表现为「所有图标都不显示」（2026-10-24 真机排查结论，详见 Icon.tsx 注释）。
 *
 * 启动流程：`init()` 只恢复持久化的后端地址，**不**顺带拉第一页
 * （审查报告 P0-3：那样会和素材库挂载时的请求重复，冷启动两次第一页）。
 */

import { useEffect } from 'react'
import { Stack } from 'expo-router'
import { StatusBar } from 'expo-status-bar'
import { SafeAreaProvider } from 'react-native-safe-area-context'
import { GestureHandlerRootView } from 'react-native-gesture-handler'
import { useInspirationStore } from '../hooks/useInspirations'
import { ThemeProvider, useTheme } from '../hooks/useTheme'
import ErrorBoundary from '../components/ErrorBoundary'
import ShareIntentBridge from '../components/ShareIntentBridge'
import UpdateChecker from '../components/UpdateChecker'
import { initNotificationHandler } from '../utils/notify'

/** 导航栈：Stack 页面保留原生 header（系统返回手势与返回键不能丢） */
function RootNavigator() {
  const theme = useTheme()

  const stackOptions = {
    headerShown: false,
    contentStyle: { backgroundColor: theme.color.bgPage },
  } as const

  /** Stack 页的通用 header 样式（跟主题走，暗色下不出现白条） */
  const headerOptions = {
    headerShown: true,
    headerBackTitle: '返回',
    presentation: 'card',
    headerStyle: { backgroundColor: theme.color.bgSurface },
    headerTintColor: theme.color.textPrimary,
    headerTitleStyle: { color: theme.color.textPrimary },
  } as const

  return (
    <>
      <StatusBar style={theme.mode === 'dark' ? 'light' : 'dark'} />
      <Stack screenOptions={stackOptions}>
        <Stack.Screen name="(tabs)" />
        <Stack.Screen name="detail/[id]" options={{ ...headerOptions, title: '素材详情' }} />
        <Stack.Screen name="tasks" options={{ ...headerOptions, title: '后台任务' }} />
        <Stack.Screen name="task/[id]" options={{ ...headerOptions, title: '任务详情' }} />
        <Stack.Screen name="collections" options={{ ...headerOptions, title: '收藏合集' }} />
        <Stack.Screen name="collection/[id]" options={{ ...headerOptions, title: '合集内容' }} />
        <Stack.Screen name="persons" options={{ ...headerOptions, title: '人物' }} />
        <Stack.Screen name="person/[id]" options={{ ...headerOptions, title: '人物作品' }} />
        <Stack.Screen name="tags" options={{ ...headerOptions, title: '标签管理' }} />
        <Stack.Screen name="generate" options={{ ...headerOptions, title: '出图记录' }} />
        <Stack.Screen name="generate/new" options={{ ...headerOptions, title: '新建出图' }} />
        <Stack.Screen name="generate/[id]" options={{ ...headerOptions, title: '候选图' }} />
        <Stack.Screen name="scrape/f2" options={{ ...headerOptions, title: '抖音采集' }} />
        <Stack.Screen name="scrape/xhs" options={{ ...headerOptions, title: '小红书采集' }} />
        <Stack.Screen name="rate/random" options={{ ...headerOptions, title: '随机评分' }} />
        <Stack.Screen name="rate/person" options={{ ...headerOptions, title: '人物优先评分' }} />
      </Stack>
    </>
  )
}

export default function RootLayout() {
  useEffect(() => {
    // 前台通知处理器：不设置的话 App 在前台时通知栏看不到任何东西（真机踩坑）
    initNotificationHandler()
    // 启动初始化：只恢复持久化的自定义后端地址（列表由素材库挂载时拉取）
    void useInspirationStore.getState().init()
  }, [])

  return (
    <ErrorBoundary>
      {/* 看图缩放/拖动依赖 gesture-handler（Android 必须包 RootView） */}
      <GestureHandlerRootView style={{ flex: 1 }}>
        <SafeAreaProvider>
        <ThemeProvider>
          {/* 分享 Intent：小红书/抖音/相册分享进来直接入库 */}
          <ShareIntentBridge />
      <UpdateChecker />
          <RootNavigator />
        </ThemeProvider>
        </SafeAreaProvider>
      </GestureHandlerRootView>
    </ErrorBoundary>
  )
}
