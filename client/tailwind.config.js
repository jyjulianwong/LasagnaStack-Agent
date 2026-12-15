/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        porcelain: "var(--porcelain)",
        plate: "var(--plate)",
        ink: "var(--ink)",
        muted: "var(--muted)",
        basil: "var(--basil)",
        "basil-soft": "var(--basil-soft)",
        saffron: "var(--saffron)",
        rule: "var(--rule)",
      },
      fontFamily: {
        sans: ['"Bricolage Grotesque"', "system-ui", "sans-serif"],
      },
    },
  },
  plugins: [],
};
