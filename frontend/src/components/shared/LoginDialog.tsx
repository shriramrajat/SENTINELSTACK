"use client";

import { useState } from "react";
import { useForm } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";
import { z } from "zod";
import { Lock, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { useAuth } from "@/hooks/use-auth";
import { ApiError } from "@/lib/api/client";

const LoginFormSchema = z.object({
  email: z.string().email("Enter a valid operator email address."),
  password: z.string().min(4, "Password must be at least 4 characters."),
});

type LoginFormValues = z.infer<typeof LoginFormSchema>;

export function LoginDialog() {
  const { loginModalOpen, setLoginModalOpen, login } = useAuth();
  const [serverError, setServerError] = useState<string | null>(null);

  const {
    register,
    handleSubmit,
    formState: { errors, isSubmitting },
    reset,
  } = useForm<LoginFormValues>({
    resolver: zodResolver(LoginFormSchema),
  });

  if (!loginModalOpen) return null;

  const onSubmit = async (values: LoginFormValues) => {
    setServerError(null);
    try {
      await login(values.email, values.password);
      reset();
    } catch (err) {
      setServerError(
        err instanceof ApiError ? err.detail : "Authentication failed. Check credentials."
      );
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4 backdrop-blur-sm"
      role="dialog"
      aria-modal="true"
      aria-labelledby="login-dialog-title"
    >
      <div className="w-full max-w-md rounded-lg border border-slate-800 bg-[#0d131f] p-6 shadow-2xl">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2">
            <Lock className="h-4 w-4 text-sky-400" />
            <h2 id="login-dialog-title" className="text-base font-semibold text-slate-100">
              Operator Sign In
            </h2>
          </div>
          <button
            type="button"
            aria-label="Close sign-in dialog"
            onClick={() => setLoginModalOpen(false)}
            className="rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-slate-100"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <p className="mt-1 text-xs text-slate-400">
          Authenticate via <code>/auth/login</code> using an administrator account.
        </p>

        <form onSubmit={handleSubmit(onSubmit)} noValidate className="mt-4 space-y-4">
          <div>
            <label htmlFor="operator-email" className="mb-1 block text-xs font-medium text-slate-300">
              Email
            </label>
            <Input
              id="operator-email"
              type="email"
              placeholder="admin@sentinelstack.local"
              {...register("email")}
            />
            {errors.email ? (
              <p className="mt-1 text-xs text-red-400">{errors.email.message}</p>
            ) : null}
          </div>

          <div>
            <label htmlFor="operator-password" className="mb-1 block text-xs font-medium text-slate-300">
              Password
            </label>
            <Input
              id="operator-password"
              type="password"
              placeholder="••••••••"
              {...register("password")}
            />
            {errors.password ? (
              <p className="mt-1 text-xs text-red-400">{errors.password.message}</p>
            ) : null}
          </div>

          {serverError ? (
            <div className="rounded-md border border-red-500/30 bg-red-950/40 px-3 py-2 text-xs text-red-300">
              {serverError}
            </div>
          ) : null}

          <div className="flex justify-end gap-2 pt-2">
            <Button
              type="button"
              variant="outline"
              onClick={() => setLoginModalOpen(false)}
            >
              Cancel
            </Button>
            <Button type="submit" disabled={isSubmitting}>
              {isSubmitting ? "Signing in..." : "Sign In"}
            </Button>
          </div>
        </form>
      </div>
    </div>
  );
}
