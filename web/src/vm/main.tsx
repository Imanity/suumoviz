import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { VMApp } from './VMApp'
import '../styles.css'
import './vm.css'

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <VMApp />
  </StrictMode>,
)
