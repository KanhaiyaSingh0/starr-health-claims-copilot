/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{js,ts,jsx,tsx}"],
  theme: {
    extend: {
      colors: {
        ink: "#172a3a",
        muted: "#718096",
        canvas: "#f6f8fb",
        brand: "#236b63",
      },
      boxShadow: {
        panel: "0 12px 35px rgba(23, 42, 58, 0.06)",
      },
    },
  },
  plugins: [],
};
