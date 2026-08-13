import { afterEach, describe, expect, it, vi } from 'vitest'
import type { SavedSite, V2SiteBinding } from '../types/site'
import { deleteSavedSiteEverywhere } from './siteDeletion'

const binding: V2SiteBinding = {
  workspaceId: '11111111-1111-4111-8111-111111111111',
  siteId: '22222222-2222-4222-8222-222222222222',
  siteVersion: 3,
}

function savedSite(id: string, v2Binding?: V2SiteBinding): SavedSite {
  return { id, v2Binding } as SavedSite
}

describe('saved site deletion lifecycle', () => {
  afterEach(() => localStorage.clear())

  it('deletes a linked canonical site before persisting local removal', async () => {
    const linked = savedSite('linked', binding)
    const retained = savedSite('retained')
    const calls: string[] = []
    const deleteCanonical = vi.fn(async () => { calls.push('canonical') })
    const persist = vi.fn((next: SavedSite[]) => { calls.push(`persist:${next.map((site) => site.id).join(',')}`); return true })

    await expect(deleteSavedSiteEverywhere(linked, [linked, retained], persist, deleteCanonical)).resolves.toBe(true)

    expect(calls).toEqual(['canonical', 'persist:retained'])
    expect(deleteCanonical).toHaveBeenCalledWith(binding, linked.id)
  })

  it('leaves local and D1 persistence untouched when canonical deletion fails', async () => {
    const linked = savedSite('linked', binding)
    const persist = vi.fn(() => true)
    const deleteCanonical = vi.fn(async () => { throw new Error('This account cannot access the linked canonical workspace site.') })

    await expect(deleteSavedSiteEverywhere(linked, [linked], persist, deleteCanonical)).rejects.toThrow(/cannot access/i)
    expect(persist).not.toHaveBeenCalled()
  })

  it('keeps the existing local-only deletion behavior for unlinked sites', async () => {
    const unlinked = savedSite('unlinked')
    const retained = savedSite('retained')
    const deleteCanonical = vi.fn()
    const persist = vi.fn(() => true)

    await expect(deleteSavedSiteEverywhere(unlinked, [unlinked, retained], persist, deleteCanonical)).resolves.toBe(true)
    expect(deleteCanonical).not.toHaveBeenCalled()
    expect(persist).toHaveBeenCalledWith([retained])
  })

  it('resumes safely when canonical deletion succeeded but portfolio persistence failed', async () => {
    const linked = savedSite('linked', binding)
    const deleteCanonical = vi.fn(async () => undefined)
    const firstPersist = vi.fn(() => false)

    await expect(deleteSavedSiteEverywhere(linked, [linked], firstPersist, deleteCanonical)).resolves.toBe(false)
    expect(deleteCanonical).toHaveBeenNthCalledWith(1, binding, linked.id)

    const retryPersist = vi.fn(async () => true)
    await expect(deleteSavedSiteEverywhere(linked, [linked], retryPersist, deleteCanonical)).resolves.toBe(true)
    expect(deleteCanonical).toHaveBeenNthCalledWith(2, binding, linked.id, undefined, true)
    expect(retryPersist).toHaveBeenCalledWith([])
  })

  it('continues portfolio persistence when the recovery hint cannot use localStorage', async () => {
    const linked = savedSite('linked', binding)
    const deleteCanonical = vi.fn(async () => undefined)
    const persist = vi.fn(async () => true)
    const setItem = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new DOMException('full', 'QuotaExceededError')
    })

    await expect(deleteSavedSiteEverywhere(linked, [linked], persist, deleteCanonical)).resolves.toBe(true)
    expect(persist).toHaveBeenCalledWith([])
    setItem.mockRestore()
  })
})
