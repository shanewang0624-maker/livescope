import type { Config } from 'tailwindcss'

/**
 * coss.com/ui 精密仪器风 Tailwind 主题。
 * 取值全部映射自旧项目已验证的 tokens.css / coss.css（深色为默认基底）。
 * 规则：组件里禁止写死色值，一律走这里的语义类名。
 */
export default {
  content: ['./index.html', './src/**/*.{ts,tsx}'],
  darkMode: ['selector', '[data-theme="dark"]'],
  theme: {
    extend: {
      colors: {
        canvas: 'var(--bg-canvas)',
        surface: 'var(--bg-surface)',
        elevated: 'var(--bg-elevated)',
        subtle: 'var(--bg-subtle)',
        line: {
          subtle: 'var(--border-subtle)',
          DEFAULT: 'var(--border-default)',
          strong: 'var(--border-strong)',
        },
        ink: {
          DEFAULT: 'var(--text-primary)',
          secondary: 'var(--text-secondary)',
          muted: 'var(--text-muted)',
        },
        accent: {
          DEFAULT: 'var(--accent)',
          hover: 'var(--accent-hover)',
          tint: 'var(--accent-tint)',
          line: 'var(--accent-line)',
        },
        live: { DEFAULT: 'var(--state-live)', bg: 'var(--state-live-bg)' },
        warn: { DEFAULT: 'var(--state-warn)', bg: 'var(--state-warn-bg)' },
        danger: { DEFAULT: 'var(--state-error)', bg: 'var(--state-error-bg)' },
        neutral: { DEFAULT: 'var(--state-neutral)', bg: 'var(--state-neutral-bg)' },
      },
      borderRadius: {
        sm: '4px',
        DEFAULT: '6px',
        md: '6px',
        lg: '8px',
      },
      fontFamily: {
        sans: ['var(--font-sans)'],
        mono: ['var(--font-mono)'],
      },
      height: {
        topbar: 'var(--topbar-h)',
        control: 'var(--control-h)',
      },
      width: {
        control: 'var(--control-h)',
      },
      fontSize: {
        '2xs': ['10.5px', '1.5'],
        xs: ['11.5px', '1.5'],
        sm: ['12.5px', '1.55'],
        base: ['13px', '1.72'],
      },
      spacing: {
        topbar: 'var(--topbar-h)',
      },
      boxShadow: {
        popover: '0 12px 32px rgba(0,0,0,.55)',
      },
      transitionTimingFunction: {
        precise: 'cubic-bezier(.2,.7,.3,1)',
      },
    },
  },
  plugins: [],
} satisfies Config
