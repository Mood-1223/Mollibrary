import type { OutputRow } from '../api'

// 与后端 book_maker/bilingual_outputs.py 的单一分类源对应：
// 正本、语言变体（_bilingual_<locale>）、日语助读版及一切排版版本可导出转换；
// temp 中间文件与未排版未注音的普通 preview 一律不可；排版来源放宽到 preview。
export function isConvertibleOutput(output: OutputRow): boolean {
  return !output.temp && (output.canonical || !!output.locale || output.layout || !!output.study)
}

export function isLayoutSourceOutput(output: OutputRow): boolean {
  return output.format.toLowerCase() === 'epub'
    && !output.temp
    && (output.canonical || output.preview || !!output.locale || output.layout || !!output.study)
}
