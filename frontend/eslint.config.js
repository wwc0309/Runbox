/** 检查类型脚本、未使用符号与 Hook 调用顺序。 */
import js from '@eslint/js'
import ts from 'typescript-eslint'
import hooks from 'eslint-plugin-react-hooks'
export default ts.config(js.configs.recommended,...ts.configs.recommended,{plugins:{'react-hooks':hooks},rules:{'react-hooks/rules-of-hooks':'error'}})