/** 首页：装修页渲染 + 定店展示（装修配置见 data/decoration_home.json） */
import { View, Text } from '@tarojs/components'
import { useEffect, useState } from 'react'
import { processEnterStore, getCachedStore, Store } from '../../common/storeManager'
import { trackPageView } from '../../utils/track'

export default function Home() {
  const [store, setStore] = useState<Store | null>(getCachedStore())

  useEffect(() => {
    trackPageView('home')
    processEnterStore().then(setStore).catch((e) => console.error('[home] store fail', e))
  }, [])

  return (
    <View className='home'>
      <Text className='store-bar'>{store ? store.name : '正在定位门店…'}</Text>
      {/* TODO(关4-1) 这里读取 navigation.backgroundImg/背景色，装修新增配置项后要同步渲染 */}
    </View>
  )
}
