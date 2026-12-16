'use client';

import { useEffect } from 'react';
import { useRouter } from 'next/navigation';
import { currentToken } from '@/store/auth-store';

/** The installation's address. A saved session goes straight in (the first
 *  request it is refused sends it back to the login form); anyone else logs in. */
export default function Home() {
  const router = useRouter();

  useEffect(() => {
    router.replace(currentToken() ? '/dashboard' : '/auth/login');
  }, [router]);

  return <div></div>;
}
