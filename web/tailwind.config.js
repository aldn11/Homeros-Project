/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        parchment: "#FAF3E8",
        "parchment-elevated": "#F2E6D5",
        "sand-border": "#D8B899",
        ink: "#3D1A0B",
        "ink-muted": "#7A4326",
        terracotta: "#B84D24",
        "terracotta-dark": "#943A18",
        "ochre-light": "#E5A982",
        cypress: "#3E6B48",
        "amber-gold": "#C27D20",
        "crimson-clay": "#A63228",
      },
      fontFamily: {
        serif: ['"Cormorant Garamond"', "Georgia", "serif"],
        sans: ['"Plus Jakarta Sans"', "system-ui", "sans-serif"],
        mono: ['"JetBrains Mono"', "ui-monospace", "SFMono-Regular", "monospace"],
      },
      boxShadow: {
        editorial: "2px 2px 0px #3D1A0B",
        "editorial-sm": "2px 2px 0px rgba(61, 26, 11, 0.22)",
      },
    },
  },
  plugins: [],
};
