import React from 'react'
import ReactDOM from 'react-dom/client'
import { BrowserRouter } from 'react-router-dom'
import App from './App'
import './styles.css'

// dev (vite dev / :5173) 在 tab title 加 (dev) 標記，避免跟 prod tab 搞混
if (import.meta.env.DEV) {
  document.title = 'Follow the Tim (dev)'
}

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <BrowserRouter>
      <App />
    </BrowserRouter>
  </React.StrictMode>,
)
