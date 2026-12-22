/**
 * 路由规范（课件 3.2）：当前设计约定，路由必须有三级。
 * 形如 /decoration/home-edit/edit —— 一级业务域 / 二级模块 / 三级页面。
 */
export default [
  { path: '/', redirect: '/decoration/home-edit/edit' },
  {
    path: '/decoration',
    routes: [
      {
        path: '/decoration/home-edit',
        routes: [
          { path: '/decoration/home-edit/edit', component: '@/pages/decoration/home-edit' },
        ],
      },
    ],
  },
  {
    path: '/marketing',
    routes: [
      {
        path: '/marketing/coupon',
        routes: [
          { path: '/marketing/coupon/list', component: '@/pages/marketing/coupon/list' },
          { path: '/marketing/coupon/fabao', component: '@/pages/marketing/coupon/fabao' },
        ],
      },
    ],
  },
  // TODO(关4-2) 新增券类型的配置页仍然复用 /marketing/coupon/list，通过 productCode 区分，不要新建路由
]
