/** 仅为本地夹具计算内容指纹，不参与授权。 */
import { sha256 } from '@noble/hashes/sha256'
import { bytesToHex } from '@noble/hashes/utils'
/** 对文本取摘要。
 * @param value 原文
 * @returns 十六进制指纹
 */
export const sha = (value: string) => bytesToHex(sha256(new TextEncoder().encode(value)))
