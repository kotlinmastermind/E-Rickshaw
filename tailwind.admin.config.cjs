/** Production Tailwind build for the Admin SPA. */
module.exports = {
  content: ['./backend/static/admin/index.html'],
  darkMode: 'class',
  theme: {
    extend: {
      fontFamily: {
        sans: ['"Plus Jakarta Sans"', 'Inter', 'system-ui', '-apple-system', 'BlinkMacSystemFont', '"Segoe UI"', 'sans-serif'],
        mono: ['"JetBrains Mono"', 'ui-monospace', 'SFMono-Regular', 'Menlo', 'Monaco', 'Consolas', 'monospace'],
      },
      colors: {
        obsidian: '#07090E',
        surface: '#0D111A',
        card: '#131926',
        elevated: '#1A2234',
        border: 'rgba(255, 255, 255, 0.08)',
        borderHighlight: 'rgba(0, 242, 254, 0.3)',
        cyan: { glow: '#00F2FE', dim: 'rgba(0, 242, 254, 0.15)' },
        emerald: { glow: '#10B981', dim: 'rgba(16, 185, 129, 0.15)' },
        amber: { glow: '#F59E0B', dim: 'rgba(245, 158, 11, 0.15)' },
        crimson: { glow: '#EF4444', dim: 'rgba(239, 68, 68, 0.15)' },
      },
    },
  },
  plugins: [],
};
