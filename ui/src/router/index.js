import { createRouter, createWebHistory } from 'vue-router'

const routes = [
  {
    path: '/login',
    name: 'Login',
    component: () => import('../views/Login.vue'),
    meta: { public: true }
  },
  {
    path: '/',
    name: 'Home',
    component: () => import('../views/Home.vue')
  },
  {
    path: '/ai-cases',
    name: 'AiCases',
    component: () => import('../views/AiCases.vue')
  },
  {
    path: '/api-test',
    name: 'ApiTest',
    component: () => import('../views/ApiTest.vue')
  },
  {
    path: '/test-plan',
    name: 'TestPlan',
    component: () => import('../views/TestPlan.vue')
  },
  {
    path: '/skills',
    name: 'Skills',
    component: () => import('../views/Skills.vue')
  },
  {
    path: '/llm',
    name: 'LLM',
    component: () => import('../views/LLM.vue')
  },
  {
    path: '/workspaces',
    name: 'Workspaces',
    component: () => import('../views/Workspaces.vue')
  },
  {
    path: '/pentest',
    name: 'Pentest',
    component: () => import('../views/Pentest.vue')
  },
  {
    path: '/mock',
    name: 'Mock',
    component: () => import('../views/Mock.vue')
  },
  {
    // 测试计划报告只读分享页：IM 通知卡片里的「查看报告」指向这里。
    // 不登录也能看，靠链接里的签名令牌 st 鉴权（后端 /api/v1/shared/*）
    path: '/share/plan-report/:id',
    name: 'SharePlanReport',
    component: () => import('../views/SharePlanReport.vue'),
    meta: { public: true }
  }
]

const router = createRouter({
  history: createWebHistory(),
  routes
})

// ── 导航守卫：未登录跳转到登录页 ─────────────────────────────────────────────
router.beforeEach((to) => {
  if (to.meta.public) return true
  const token = localStorage.getItem('token')
  if (!token) {
    // 不把登录页自身记入 redirect，避免登录成功后跳回登录页死循环
    const redirect = to.path !== '/login' ? to.fullPath : '/'
    return { path: '/login', query: { redirect } }
  }
  return true
})

export default router
