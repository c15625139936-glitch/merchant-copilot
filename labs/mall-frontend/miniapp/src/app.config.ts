export default {
  pages: [
    'pages/home/index',
    'pages/detail/index',
    'pages/cart/index',
    'pages/settle/index',
    'pages/order/list/index',
    'pages/order/detail/index',
    'pages/aftersale/index/index'
  ],
  subPackages: [
    // TODO(关5): 把营销活动（九宫格/大转盘/砸金蛋）挪进分包，主包只留主链路
  ],
  window: { navigationBarTitleText: '云栖生活', navigationBarBackgroundColor: '#ffffff' }
}
