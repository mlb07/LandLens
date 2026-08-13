import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { AssemblyEnrichmentPanel } from './AssemblyEnrichmentPanel'
import type { V2AssemblyEnrichment } from '../types/site'

describe('AssemblyEnrichmentPanel', () => {
  it('shows complete-site summary, questions, and non-conclusion disclaimers', () => {
    const enrichment: V2AssemblyEnrichment = {
      jobId: '66666666-6666-4666-8666-666666666666', status: 'succeeded', siteSnapshotId: '11111111-1111-4111-8111-111111111111', siteVersion: 3, isCurrentSiteVersion: true, isCurrentInputs: true, intendedUse: 'residential', receivedAt: '2026-08-12T00:00:00Z',
      summary: { parcelCount: 3, grossGisAcres: 125, appraisalAcres: 124, ownershipCount: null, isContiguous: true, uniqueConstraintAcres: 20, mappedUnconstrainedAcres: 105, dataCompleteness: 82, isFullSiteAnalysis: true },
      metrics: [], evidence: [],
      score: { profileKey: 'residential-greenfield-v1', profileVersion: 1, overallScore: 74, confidence: 82, recommendation: 'advance', components: [{ category: 'physical_constraints', label: 'Physical constraints', score: 71, explanation: 'Complete-site union.' }], redFlags: ['Mapped floodway'], openQuestions: ['Confirm access rights'] },
    }
    render(<AssemblyEnrichmentPanel enrichment={enrichment} />)
    expect(screen.getByText('3 parcels · 82% evidence')).toBeInTheDocument()
    expect(screen.getByText('Mapped floodway')).toBeInTheDocument()
    expect(screen.getByText('Confirm access rights')).toBeInTheDocument()
    expect(screen.getByText(/not legal access/i)).toBeInTheDocument()
  })
})
