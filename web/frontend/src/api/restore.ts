import { API_BASE, ApiError, api, request } from './client'
import type { ApiErrorBody, JobAccepted } from './types'

export interface RestorePreview {
  archive: string
  sha256: string
  format_version: number | null
  app_version: string | null
  git_commit: string | null
  created_at: string | null
  schema_revision: string | null
  probe_count: number | null
  account_count: number | null
  web_user_count: number | null
  ca_sha256: string | null
  ca_differs: boolean | null
}

interface StagedRestore {
  upload_id: string
  preview: RestorePreview
}

function path(code?: string) {
  return code === undefined ? '/system/restore' : '/auth/setup/restore'
}

export function previewBackup(backup: string) {
  return api.post<StagedRestore>('/system/restore/preview', { backup })
}

// Fetch has no upload progress events. Let the browser supply the multipart
// boundary and stream the file rather than buffering an export in memory.
export function uploadExport(file: File, progress: (percent: number) => void, code?: string) {
  return new Promise<StagedRestore>((resolve, reject) => {
    const xhr = new XMLHttpRequest()
    xhr.open('POST', `${API_BASE}${path(code)}/uploads`)
    if (code !== undefined) xhr.setRequestHeader('X-Setup-Code', code)
    else xhr.setRequestHeader('X-Requested-With', 'XMLHttpRequest')
    xhr.responseType = 'json'
    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable) progress(Math.floor((100 * event.loaded) / event.total))
    }
    xhr.onerror = () => reject(ApiError.network(xhr.statusText))
    xhr.onload = () => {
      if (xhr.status === 200 && xhr.response?.preview) {
        resolve(xhr.response)
        return
      }
      const error: ApiErrorBody | undefined = xhr.response?.error
      if (error) reject(new ApiError(error, xhr.status))
      else reject(ApiError.network(`HTTP ${xhr.status}`))
    }
    const data = new FormData()
    data.append('file', file)
    xhr.send(data)
  })
}

export function applyRestore(upload_id: string, confirmation: string, code?: string) {
  return request<JobAccepted>(path(code), {
    method: 'POST',
    body: { upload_id, confirmation },
    headers: code === undefined ? undefined : { 'X-Setup-Code': code },
  })
}
