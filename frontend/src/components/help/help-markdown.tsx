'use client'

import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'

import { cn } from '@/lib/utils'
import { fromMyst, resolveLink, uniqueSlug } from '@/lib/help'

/** The words of a rendered node, for a heading's anchor. */
function textOf(node: any): string {
  if (!node) return ''
  if (node.type === 'text') return node.value ?? ''
  return (node.children ?? []).map(textOf).join('')
}

/**
 * Gives every heading the anchor the manual's links use (lib/help.ts), in
 * the order they stand, so that a second "Settings" becomes settings-1 as it
 * does in the published manual.
 */
function headingAnchors() {
  return (tree: any) => {
    const used = new Map<string, number>()
    const walk = (node: any) => {
      if (node.type === 'element' && /^h[1-6]$/.test(node.tagName)) {
        node.properties = { ...(node.properties ?? {}), id: uniqueSlug(textOf(node), used) }
      }
      for (const child of node.children ?? []) walk(child)
    }
    walk(tree)
  }
}

/**
 * A chapter of the manual, or one section of it, as the pages show it. Links
 * to other chapters go through `onNavigate` (the Help page changes chapter,
 * the side panel stays a panel); links to other sites open in a new tab;
 * pictures are shown only when they come with the manual — nothing is
 * fetched from outside, so the page works without the internet.
 */
export function HelpMarkdown({ doc, markdown, onNavigate, className, compact = false, shift = 0 }: {
  doc: string
  markdown: string
  onNavigate: (doc: string, anchor: string) => void
  className?: string
  /** In the side panel: smaller headings. */
  compact?: boolean
  /** Heading levels added below the page's own (the Help page's h1 is "Help"): looks unchanged. */
  shift?: number
}) {
  const h = (level: 1 | 2 | 3 | 4) => {
    const sizes = compact
      ? ['text-lg', 'text-base', 'text-sm', 'text-sm']
      : ['text-2xl', 'text-lg', 'text-base', 'text-sm']
    const Tag = `h${Math.min(6, level + shift)}` as 'h1'
    const Heading = ({ id, children }: { id?: string; children?: React.ReactNode }) => (
      <Tag id={id} className={cn('scroll-mt-20 font-semibold tracking-tight first:mt-0',
        sizes[level - 1], level === 1 ? 'mb-3 mt-0' : level === 2 ? 'mb-2 mt-8 border-b pb-1' : 'mb-1.5 mt-5')}>
        {children}
      </Tag>
    )
    return Heading
  }
  return (
    <div className={cn('min-w-0 break-words text-sm leading-6 [overflow-wrap:anywhere]', className)}>
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        rehypePlugins={[headingAnchors]}
        components={{
          h1: h(1), h2: h(2), h3: h(3), h4: h(4),
          p: ({ children }) => <p className="my-2.5">{children}</p>,
          ul: ({ children }) => <ul className="my-2.5 list-disc space-y-1 pl-5">{children}</ul>,
          ol: ({ children }) => <ol className="my-2.5 list-decimal space-y-1 pl-5">{children}</ol>,
          blockquote: ({ children }) => (
            <blockquote className="my-3 rounded-md border-l-4 border-primary/50 bg-muted/40 px-3 py-1 [&>p]:my-1.5">{children}</blockquote>
          ),
          a: ({ href, children }) => {
            const link = resolveLink(doc, href)
            if (link.kind === 'help') {
              return (
                <a href={`/help?doc=${encodeURIComponent(link.doc)}${link.anchor ? `#${encodeURIComponent(link.anchor)}` : ''}`}
                   onClick={(e) => { e.preventDefault(); onNavigate(link.doc, link.anchor) }}
                   className="font-medium text-primary underline underline-offset-2">{children}</a>
              )
            }
            if (link.kind === 'external') {
              return <a href={link.href} target="_blank" rel="noreferrer noopener"
                        className="font-medium text-primary underline underline-offset-2">{children}</a>
            }
            if (link.kind === 'file') {
              return <a href={link.src} target="_blank" rel="noreferrer noopener"
                        className="font-medium text-primary underline underline-offset-2">{children}</a>
            }
            return <span>{children}</span>
          },
          img: ({ src, alt }) => {
            const link = resolveLink(doc, typeof src === 'string' ? src : '')
            // eslint-disable-next-line @next/next/no-img-element
            return link.kind === 'file' ? <img src={link.src} alt={alt ?? ''} className="my-3 max-w-full rounded-md border" /> : null
          },
          code: ({ children }) => <code className="rounded bg-muted px-1 py-0.5 font-mono text-[0.8rem]">{children}</code>,
          pre: ({ children }) => (
            <pre className="my-3 overflow-x-auto rounded-md border bg-muted/60 p-3 text-xs leading-5 [overflow-wrap:normal] [&_code]:bg-transparent [&_code]:p-0">
              {children}
            </pre>
          ),
          hr: () => <hr className="my-6 border-border" />,
          table: ({ children }) => (
            <div className="my-3 overflow-x-auto rounded-md border">
              <table className="w-full text-sm [overflow-wrap:normal]">{children}</table>
            </div>
          ),
          th: ({ children }) => <th className="border-b bg-muted/50 px-2 py-1.5 text-left font-semibold">{children}</th>,
          td: ({ children }) => <td className="border-b px-2 py-1.5 align-top">{children}</td>,
        }}
      >
        {fromMyst(markdown)}
      </ReactMarkdown>
    </div>
  )
}
