/** 启动本地控制台，注册全局查询和提示上下文。 */
import { createRoot } from 'react-dom/client'
import { BrowserRouter } from 'react-router-dom'
import { QueryClientProvider } from '@tanstack/react-query'
import { Provider } from '@radix-ui/react-tooltip'
import { client } from './stores/runStore'
import { installMotion } from './design/motion'
import App from './App'
import './styles/globals.css'
installMotion()
createRoot(document.getElementById('root')!).render(
  <QueryClientProvider client={client}>
    <BrowserRouter>
      <Provider delayDuration={300}>
        <App />
      </Provider>
    </BrowserRouter>
  </QueryClientProvider>,
)
