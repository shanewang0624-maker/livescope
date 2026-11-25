/**
 * Mock 数据源：Phase 0 用于验证布局与虚拟列表性能。
 * 后续接真实引擎时，只需把本文件替换为 SSE 客户端，组件契约不变。
 */

export interface ChatMessage {
  id: number
  user: string
  text: string
  ts: number
}

export interface SpeechLine {
  id: number
  ts: number
  text: string
}

export interface Product {
  id: number
  index: number
  title: string
  price: number
  origin?: number
  image?: string
  spec: string
  /** 当前讲解中的那一件 */
  current?: boolean
}

export interface Room {
  id: string
  name: string
  title: string
  live: boolean
  online: number
  avatarHue: number
  monitored: boolean
}

const NAMES = ['小鹿', '阿哲', 'Forest', '零点', '橘子汽水', 'Nova', '山有木兮', '晚风', 'K.', '青柠']
const CHAT_TEXTS = [
  '这个颜色好显白',
  '主播身高体重多少呀',
  '30 号还有货吗',
  '刚拍了一件',
  '链接在哪',
  '这个和上次那件一样吗',
  '面料是纯棉吗',
  '已下单，等发货',
  '能便宜点吗',
  '有没有大码',
  '好看好看',
  '库存还有多少',
]
const SPEECH_TEXTS = [
  '欢迎刚进来的宝宝，我们现在在播的是这一季的新款外套，面料是双面呢，垂感特别好。',
  '手上这个尺码是 M 码，160 身高 100 斤穿 M 码刚好，喜欢宽松的可以拍大一码。',
  '这件有三个颜色，黑色、燕麦色和雾霾蓝，黑色最百搭，燕麦色最显白。',
  '价格是 399，今天直播间下单减 50，到手 349，还包邮。',
  '小黄车 12 号链接就是这一件，点进去可以直接拍，尺码表在商品详情里。',
  '我们家的面料都是自己工厂出货，不会起球不会掉色，可以放心拍。',
]

let seq = 0
export const nextId = () => ++seq

export function makeChat(): ChatMessage {
  return {
    id: nextId(),
    user: NAMES[Math.floor(Math.random() * NAMES.length)],
    text: CHAT_TEXTS[Math.floor(Math.random() * CHAT_TEXTS.length)],
    ts: Date.now(),
  }
}

export function makeSpeech(): SpeechLine {
  return {
    id: nextId(),
    ts: Date.now(),
    text: SPEECH_TEXTS[Math.floor(Math.random() * SPEECH_TEXTS.length)],
  }
}

const TITLES = [
  '双面呢短款外套 燕麦色',
  '高腰阔腿西裤 黑色',
  '羊毛混纺针织开衫',
  '复古格纹半身裙',
  '真丝质感衬衫 雾霾蓝',
  '加厚打底杉 三色可选',
  '宽松工装夹克 卡其',
  '小香风套装 两件套',
]

export const MOCK_PRODUCTS: Product[] = TITLES.map((title, i) => ({
  id: i + 1,
  index: i + 1,
  title,
  price: [349, 259, 429, 299, 239, 129, 399, 599][i],
  origin: [399, 299, 499, 349, 279, 159, 459, 699][i],
  spec: ['M/L/XL', 'S/M/L', '均码', 'S/M/L', 'S/M/L', '均码', 'M/L/XL', 'S/M'][i],
  current: i === 2,
}))

export const MOCK_ROOMS: Room[] = [
  { id: 'r1', name: '崔星星 Studio', title: '冬季新款外套专场', live: true, online: 1284, avatarHue: 210, monitored: true },
  { id: 'r2', name: 'FOREVERCAN 官方', title: '双十二预热', live: true, online: 3562, avatarHue: 150, monitored: true },
  { id: 'r3', name: 'SSVAGE 主理人', title: '新品首播', live: true, online: 842, avatarHue: 285, monitored: true },
  { id: 'r4', name: '衣橱里的猫', title: '日常穿搭', live: false, online: 0, avatarHue: 20, monitored: true },
  { id: 'r5', name: '南风知我意', title: '—', live: false, online: 0, avatarHue: 95, monitored: true },
  { id: 'r6', name: '芒果不忙', title: '—', live: false, online: 0, avatarHue: 330, monitored: false },
  { id: 'r7', name: '一只小胖橘', title: '—', live: false, online: 0, avatarHue: 45, monitored: true },
  { id: 'r8', name: 'Lumière', title: '—', live: false, online: 0, avatarHue: 260, monitored: true },
]

export const fmtTime = (ts: number) => {
  const d = new Date(ts)
  return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}:${String(d.getSeconds()).padStart(2, '0')}`
}
