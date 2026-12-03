import { getToken, getUserInfo } from '@/utils/auth'
import { createRouter, createWebHistory } from 'vue-router'

const router = createRouter({
  history: createWebHistory(import.meta.env.BASE_URL),
  routes: [
    { path: '/', redirect: '/manager/home' },
    {
      path: '/manager',
      name: 'Layout',
      component: () => import('@/layouts/Layout.vue'),
      children: [
        { path: 'home', name: 'Home', component: () => import('@/views/Home.vue') },
        { path: 'lab', name: 'Lab', component: () => import('@/views/Lab.vue') },
        { path: 'profile', name: 'Profile', component: () => import('@/views/Profile.vue') },
        { path: 'password', name: 'Password', component: () => import('@/views/Password.vue') },
        { path: 'user', name: 'User', component: () => import('@/views/User.vue') },
        { path: 'lab', name: 'Lab', component: () => import('@/views/Lab.vue') },
        { path: 'equipment', name: 'Equipment', component: () => import('@/views/Equipment.vue') },
        { path: 'training', name: 'Training', component: () => import('@/views/Training.vue') },
        { path: 'closure', name: 'Closure', component: () => import('@/views/Closure.vue') },
        { path: 'lablist', name: 'LabList', component: () => import('@/views/LabList.vue') },
        {
          path: 'lab-equipment',
          name: 'LabEquipment',
          component: () => import('@/views/LabEquipment.vue')
        },
        {
          path: 'my-reservation',
          name: 'MyReservation',
          component: () => import('@/views/MyReservation.vue')
        },
        {
          path: 'audit-reservation',
          name: 'AuditReservation',
          component: () => import('@/views/AuditReservation.vue')
        },
        {
          path: 'no-show',
          name: 'NoShow',
          component: () => import('@/views/NoShow.vue')
        },
        {
          path: 'ai-chat',
          name: 'AIChat',
          component: () => import('@/views/AIChat.vue'),
          meta: { roles: ['student'] }
        }
      ]
    },
    { path: '/login', name: 'Login', component: () => import('@/views/Login.vue') },
    { path: '/register', name: 'Register', component: () => import('@/views/Register.vue') }
  ]
})

// 路由守卫：验证 token；带 roles 的页面再按角色放行
router.beforeEach((to) => {
  if (to.path === '/login' || to.path === '/register') {
    return true
  }

  if (!getToken()) {
    return '/login'
  }

  const roles = to.meta?.roles
  if (Array.isArray(roles) && roles.length) {
    const role = getUserInfo()?.role
    if (!roles.includes(role)) {
      return '/manager/home'
    }
  }

  return true
})

export default router
