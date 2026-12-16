export type TemplateKind = 'folder' | 'file'
export const FOLDER_PRESETS = [
  '{artist} - {album} ({year})',
  '{artist} / {album}',
  '{artist} / ({year}) {album}',
  '{artist} - {album}',
  '{artist} - {album} ({year}) [{bit_depth}bit-{sampling_rate}kHz]',
]
export const FILE_PRESETS = [
  '{artist} - {title}', '{track}. {title}', '{track} - {title}', '{track} {artist} - {title}',
]
export const TEMPLATE_TOKENS = {
  folder: ['{artist}', '{album}', '{year}', '{bit_depth}', '{sampling_rate}'],
  file: ['{track}', '{title}', '{artist}', '{album}', '{year}', '{bit_depth}', '{sampling_rate}'],
}
const TOKEN_ZH: Record<string, string> = {
  '{track}': '{音轨}', '{title}': '{歌名}', '{artist}': '{歌手}', '{album}': '{专辑}',
  '{year}': '{年份}', '{bit_depth}': '{位深}', '{sampling_rate}': '{采样率}',
}
const TOKEN_EN = Object.fromEntries(Object.entries(TOKEN_ZH).map(([en, zh]) => [zh, en]))
export function templateToDisplay(value: string, lang: 'en' | 'zh') {
  return lang === 'en' ? value : value.replace(/\{([^{}:]+)(:[^{}]*)?\}/g, (token, name, spec) =>
    TOKEN_ZH[`{${name}}`] ? TOKEN_ZH[`{${name}}`].slice(0, -1) + (spec || '') + '}' : token)
}
export function displayToTemplate(value: string, lang: 'en' | 'zh') {
  return lang === 'en' ? value : value.replace(/\{([^{}:]+)(:[^{}]*)?\}/g, (token, name, spec) =>
    TOKEN_EN[`{${name}}`] ? TOKEN_EN[`{${name}}`].slice(0, -1) + (spec || '') + '}' : token)
}
export function deleteLastUnit(template: string) {
  const parts = template.split(/(\{[^}]*\})/).filter(Boolean)
  parts.pop()
  return parts.join('')
}
export function previewTemplate(template: string, kind: TemplateKind) {
  const values: Record<string, string> = { artist: 'Daft Punk', album: 'Random Access Memories', year: '2013',
    track: '1', tracknumber: '1', title: kind === 'folder' ? 'Random Access Memories' : 'Get Lucky', bit_depth: '24', sampling_rate: '96' }
  return template.replace(/\{\{|\}\}|\{([a-z_]+)(?::(0?[1-4]d)?)?\}/g, (token, name, spec) => {
    if (token === '{{' || token === '}}') return token[0]
    const value = values[name]
    if (value === undefined) return token
    // Match filename rendering for existing plain {track} templates as well as
    // explicit widths. Numeric audio tags and stored templates stay intact (#150).
    if (!spec) return name === 'track' || name === 'tracknumber' ? value.padStart(2, '0') : value
    return value.padStart(Number(spec.slice(0, -1)), spec.startsWith('0') ? '0' : ' ')
  })
}
