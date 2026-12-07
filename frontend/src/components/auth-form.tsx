import React from 'react';
import { useForm } from 'react-hook-form';
import { zodResolver } from '@hookform/resolvers/zod';
import * as z from 'zod';

import { Button } from "@/components/ui/button"
import {
    Form,
    FormControl,
    FormDescription,
    FormField,
    FormItem,
    FormLabel,
    FormMessage,
} from "@/components/ui/form"
import { Input } from "@/components/ui/input"
import { ServerStatus } from '@/components/server-status'

// Logging in only asks that both are filled: whether they are right is the
// server's answer, and an account made long ago may have a short password.
const loginSchema = z.object({
    username: z.string().min(1, 'Enter your username'),
    password: z.string().min(1, 'Enter your password'),
    confirm: z.string().optional(),
    setupCode: z.string().optional(),
});

// Creating the first administrator applies the rules the server applies
// (server/app/services/accounts.py), so the form says so before the round trip.
const setupSchema = z.object({
    username: z.string().regex(/^[A-Za-z0-9][A-Za-z0-9._-]{2,63}$/,
        '3 to 64 letters, digits, dots, dashes or underscores'),
    password: z.string().min(8, 'At least 8 characters'),
    confirm: z.string(),
    setupCode: z.string().optional(),
}).refine((v) => v.password === v.confirm, { path: ['confirm'], message: 'The two passwords differ' });

export type AuthFormValues = z.infer<typeof loginSchema>;

type AuthFormProps = {
    onSubmit: (data: AuthFormValues) => void | Promise<void>;
    /** 'setup': the first administrator of a new installation. */
    type: 'login' | 'setup';
    /** Setup from another computer than the DAQ's: also ask for the setup code. */
    askSetupCode?: boolean;
};

export function AuthForm({ onSubmit, type, askSetupCode = false }: AuthFormProps) {
    const setup = type === 'setup';
    const form = useForm<AuthFormValues>({
        resolver: zodResolver(setup ? setupSchema : loginSchema),
        defaultValues: { username: '', password: '', confirm: '', setupCode: '' },
    });

    return (
        <Form {...form}>
            {/* Labelled, not a bare dot: whether the DAQ server answers is the
                first thing to know when a login fails. */}
            <div className="mb-4 flex justify-center rounded-md border bg-muted/30">
                <ServerStatus showLabel />
            </div>
            <form onSubmit={form.handleSubmit((data) => onSubmit(data))} className="space-y-6">
                <FormField
                    control={form.control}
                    name="username"
                    render={({ field }) => (
                        <FormItem>
                            <FormLabel>Username</FormLabel>
                            <FormControl>
                                <Input placeholder="username" autoComplete="username" autoCapitalize="none" {...field} />
                            </FormControl>
                            <FormMessage />
                        </FormItem>
                    )}
                />
                <FormField
                    control={form.control}
                    name="password"
                    render={({ field, fieldState }) => (
                        <FormItem>
                            <FormLabel>Password</FormLabel>
                            <FormControl>
                                <Input placeholder="password" type="password"
                                    autoComplete={setup ? 'new-password' : 'current-password'} {...field} />
                            </FormControl>
                            {/* The hint, or the error saying the same: not both. */}
                            {setup && !fieldState.error && <FormDescription>At least 8 characters.</FormDescription>}
                            <FormMessage />
                        </FormItem>
                    )}
                />
                {setup && (
                    <FormField
                        control={form.control}
                        name="confirm"
                        render={({ field }) => (
                            <FormItem>
                                <FormLabel>Password, again</FormLabel>
                                <FormControl>
                                    <Input placeholder="password" type="password" autoComplete="new-password" {...field} />
                                </FormControl>
                                <FormMessage />
                            </FormItem>
                        )}
                    />
                )}
                {setup && askSetupCode && (
                    <FormField
                        control={form.control}
                        name="setupCode"
                        render={({ field }) => (
                            <FormItem>
                                <FormLabel>Setup code</FormLabel>
                                <FormControl>
                                    <Input placeholder="XXXX-XXXX" autoComplete="off" autoCapitalize="characters" {...field} />
                                </FormControl>
                                <FormDescription>
                                    On the DAQ computer: in <code>server.log</code>, and in
                                    <code>setup.code</code> of the installation directory
                                    (<code>server/instance</code>, or <code>WEBDAQ_HOME</code> when set).
                                </FormDescription>
                                <FormMessage />
                            </FormItem>
                        )}
                    />
                )}
                <Button type="submit" className="w-full" disabled={form.formState.isSubmitting}>
                    {setup ? 'Create administrator' : 'Log in'}
                </Button>
            </form>
        </Form>
    );
}
