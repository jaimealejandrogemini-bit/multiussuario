/** @type {import('tailwindcss').Config} */
export default {
  content: [
    "./index.html",
    "./src/**/*.{js,ts,jsx,tsx}",
  ],
  theme: {
    extend: {
      colors: {
        noc: {
          bg: "#0d1117",
          panel: "#161b22",
          border: "#30363d",
          up: "#00cc66",
          warning: "#ffaa00",
          down: "#ff4444",
          text: "#e6edf3",
        }
      }
    },
  },
  plugins: [],
}
