'use client'
import dynamic from 'next/dynamic'
import { AuthGate } from '@/components/auth-gate'
import { Layout } from '@/components/dashboard-layout'
const AgentDashboard = dynamic(() => import('@/components/tuner/agent-dashboard'), { ssr: false, loading: () => <p className="p-8 text-muted-foreground">Loading tuner dashboard…</p> })
export default function AgentPage() { return <AuthGate><Layout><AgentDashboard /></Layout></AuthGate> }
