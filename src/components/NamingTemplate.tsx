import { useId, useRef, useState } from 'react'
import { useI18n } from '../i18n'
import SettingsSelect from './SettingsSelect'
import { TEMPLATE_TOKENS, deleteLastUnit, displayToTemplate, previewTemplate, templateToDisplay, type TemplateKind } from '../namingTemplates'

export default function NamingTemplate({ kind, value, presets, onSave, extension = '.flac' }: {
  kind: TemplateKind
  value: string
  presets: string[]
  onSave: (value: string) => Promise<boolean>
  extension?: string
}) {
  const { t, lang } = useI18n()
  const editorId = useId()
  const [open, setOpen] = useState(false)
  // A late settings response may replace the initial preset. Follow it until
  // the first edit; even deliberately clearing the input counts as an edit.
  const [draft, setDraft] = useState<string>()
  const editing = draft ?? value
  const [previousCustom, setPreviousCustom] = useState<string>()
  const custom = presets.includes(value) ? previousCustom : value
  const options = custom && !presets.includes(custom) ? [...presets, custom] : presets
  const [error, setError] = useState('')
  const [saving, setSaving] = useState(false)
  const saveRequest = useRef(false)
  const editorLabel = t(kind === 'folder' ? 'set.folderEditor' : 'set.fileEditor')
  const append = (text: string) => { setDraft(current => (current ?? value) + text); setError('') }
  const save = async (next: string) => {
    if (saveRequest.current) return
    if (!/\{[a-z_]+(?::0?[1-4]d)?\}/.test(next)) { setError('set.templateEmpty'); return }
    saveRequest.current = true; setSaving(true); setError('')
    try {
      if (await onSave(next)) {
        // Keep one way back after selecting a preset, without changing the
        // persisted format or sharing history between the two editors.
        if (!presets.includes(value) && presets.includes(next)) setPreviousCustom(value)
        setOpen(false); setDraft(undefined)
      } else setError('set.templateInvalid')
    } catch { setError('set.saveError') }
    finally { saveRequest.current = false; setSaving(false) }
  }
  return <div className="min-w-0">
    <div className="flex flex-wrap items-start justify-between gap-2">
      <div className="min-w-[min(100%,16rem)] flex-1 [&_[role=combobox]>span]:whitespace-pre [&_[role=option]>span]:whitespace-pre-wrap">
        <SettingsSelect label={t(kind === 'folder' ? 'set.folderStruct' : 'set.fileNameTemplate')}
          value={templateToDisplay(value, lang)} options={options.map((item) => templateToDisplay(item, lang))}
          onSelect={(item) => { void save(displayToTemplate(item, lang)) }} disabled={saving} />
      </div>
      <button type="button" aria-label={editorLabel} aria-expanded={open} aria-controls={editorId} disabled={saving}
        onClick={() => { setOpen(!open); setDraft(undefined); setError('') }} className="secondary-button h-10 self-end px-3 text-sm">
        {open ? t('set.customClose') : t('set.customOpen')}
      </button>
    </div>
    {open && <div id={editorId} role="group" aria-label={editorLabel} className="mt-3 rounded-xl border border-border bg-bg-input p-3 animate-fade-in">
      <label className="mb-2 block text-xs font-medium text-text-secondary" htmlFor={`${editorId}-input`}>{t('set.templateInput')}</label>
      <input id={`${editorId}-input`} aria-label={editorLabel} value={templateToDisplay(editing, lang)} disabled={saving}
        onChange={(event) => { setDraft(displayToTemplate(event.target.value, lang)); setError('') }}
        className="mb-3 w-full min-w-0 rounded-lg border border-border bg-bg-card px-3 py-2 text-sm text-text-primary focus:border-purple focus:outline-none" />
      <p className="mb-2 text-xs font-medium text-text-secondary">{t('set.tokens')}</p>
      <div className="mb-3 flex flex-wrap gap-1.5">
        {TEMPLATE_TOKENS[kind].map((token) => <button key={token} disabled={saving}
          onClick={() => append(token)}
          className="rounded-md border border-transparent bg-purple-ghost px-2 py-1 text-xs font-medium text-purple-light transition-colors hover:border-purple focus-visible:outline-purple">
          {templateToDisplay(token, lang)}
        </button>)}
      </div>
      <p className="mb-2 text-xs font-medium text-text-secondary">{t('set.separators')}</p>
      <div className="mb-3 flex flex-wrap gap-1.5">
        {['-', '.', '/', '(', ')', '[', ']', 'bit', 'kHz', ' '].map((separator) => <button key={separator} disabled={saving}
          onClick={() => append(separator)}
          className="min-w-7 rounded-md border border-border bg-bg-card px-2 py-1 text-xs text-text-secondary transition-colors hover:border-purple hover:text-purple-light focus-visible:outline-purple">
          {separator.trim() || '␣'}
        </button>)}
      </div>
      <div className="flex flex-wrap gap-2">
        <button disabled={saving} onClick={() => setDraft(deleteLastUnit(editing))} className="secondary-button min-h-10 flex-1 px-3 text-sm">{t('set.deleteLast')}</button>
        <button disabled={saving} onClick={() => { void save(editing) }} className="primary-button min-h-10 flex-1 px-3 text-sm text-white">{t('set.saveTemplate')}</button>
      </div>
      {error && <p role="alert" className="mt-2 text-sm text-danger">{t(error)}</p>}
    </div>}
    <p className="mt-1.5 break-words text-xs text-text-muted">{t('set.preview')} <span className="whitespace-pre-wrap text-text-secondary">
      {previewTemplate(open ? editing : value, kind)}{kind === 'file' ? extension : ''}
    </span></p>
  </div>
}
