// Taro4 构建配置（精简版，真实项目请对照 README 与团队 docs 目录规范）
export default {
  projectName: 'yunqi-miniapp',
  designWidth: 750,
  sourceRoot: 'src',
  outputRoot: 'dist',
  framework: 'react',
  mini: { postcss: { pxtransform: { enable: true } } },
  // 主包体积红线：单包 <= 2MB，超了必须分包（见 05_埋点与性能.md）
}
