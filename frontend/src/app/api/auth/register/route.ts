import { NextResponse } from 'next/server';
import { prisma } from '@/lib/prisma';
import { hashPassword } from '@/lib/password';
import { getServerBackendBase } from '@/lib/backendServer';

const EMAIL_REGEX = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

export async function POST(req: Request) {
  try {
    const body = await req.json();
    const rawEmail = typeof body?.email === 'string' ? body.email.trim().toLowerCase() : '';
    const password = typeof body?.password === 'string' ? body.password : '';
    const rawName = typeof body?.name === 'string' ? body.name.trim() : '';

    if (!EMAIL_REGEX.test(rawEmail) || rawEmail.length > 254) {
      return NextResponse.json(
        { error: 'Please provide a valid email address.' },
        { status: 400 }
      );
    }

    if (password.length < 8 || password.length > 128) {
      return NextResponse.json(
        { error: 'Password must be between 8 and 128 characters.' },
        { status: 400 }
      );
    }

    const displayName = rawName ? rawName.slice(0, 100) : rawEmail.split('@')[0];
    const backendBase = getServerBackendBase();

    // 1. Authoritative Backend Registration
    let backendData: any = null;
    if (backendBase) {
      try {
        const backendRes = await fetch(`${backendBase}/api/v1/auth/register`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ email: rawEmail, password, full_name: displayName, name: displayName }),
          cache: 'no-store',
        });

        const data = await backendRes.json().catch(() => ({}));
        if (!backendRes.ok) {
          if (backendRes.status === 400 || backendRes.status === 409) {
            return NextResponse.json(
              { error: data?.detail || 'An account with this email already exists.' },
              { status: 400 }
            );
          }
        } else {
          backendData = data;
        }
      } catch (err) {
        console.warn('[Register] Backend registration network attempt deferred:', err);
      }
    }

    // 2. Resilient Database Persistence (PostgreSQL / Prisma)
    let createdUser: any = null;
    try {
      const existing = await prisma.user.findUnique({ where: { email: rawEmail } });
      if (existing) {
        return NextResponse.json(
          { error: 'An account with this email already exists.' },
          { status: 409 }
        );
      }

      const passwordHash = hashPassword(password);
      createdUser = await prisma.$transaction(async (tx) => {
        const user = await tx.user.create({
          data: {
            email: rawEmail,
            name: displayName,
            passwordHash,
            role: 'USER',
          },
          select: {
            id: true,
            email: true,
            name: true,
            role: true,
            createdAt: true,
          },
        });

        const workspace = await tx.workspace.create({
          data: {
            name: `${displayName}'s Workspace`,
            type: 'PERSONAL',
            ownerId: user.id,
          },
        });

        await tx.workspaceMember.create({
          data: {
            workspaceId: workspace.id,
            userId: user.id,
            role: 'ADMIN',
          },
        });

        return user;
      });
    } catch (dbErr: any) {
      if (dbErr?.code === 'P2002') {
        return NextResponse.json(
          { error: 'An account with this email already exists.' },
          { status: 409 }
        );
      }
      console.warn('[Register] Prisma database unprovisioned or unavailable; relying on backend authority:', dbErr);
    }

    // If neither backend nor Prisma registered the user, report error
    if (!createdUser && !backendData) {
      return NextResponse.json(
        { error: 'Registration service currently unavailable. Please verify connection and retry.' },
        { status: 503 }
      );
    }

    const resolvedUser = createdUser || {
      id: backendData?.user?.id || `user-${rawEmail}`,
      email: rawEmail,
      name: displayName,
      role: 'USER',
    };

    return NextResponse.json(
      { user: resolvedUser, success: true },
      { status: 201 }
    );
  } catch (error: any) {
    console.error('[Register] Error creating user account:', error);
    return NextResponse.json(
      { error: error?.message || 'Registration failed. Please try again.' },
      { status: 500 }
    );
  }
}
