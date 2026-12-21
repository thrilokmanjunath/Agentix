import { LegalPage } from '@/components/LegalPage';

export const metadata = { title: 'Terms · Agentix' };

export default function TermsPage() {
  return (
    <LegalPage title="Terms of use" updated="21 December 2026">
      <p>Agentix is open-source software released under the MIT License. By installing or using it you accept that licence and the points below.</p>

      <h2>No warranty</h2>
      <p>The software is provided as is, without warranty of any kind. Statistics, models, explanations and assistant answers can be wrong. Check results before you rely on them for decisions that matter.</p>

      <h2>Your data and your responsibility</h2>
      <ul>
        <li>You are responsible for having the right to analyse the data you add, and for following any rules that apply to it, such as consent terms or your institution&apos;s policies.</li>
        <li>If you enable a cloud AI provider, its terms apply to what is sent to it.</li>
      </ul>

      <h2>Accounts</h2>
      <p>The first account on a computer is its owner and can manage other accounts and roles. Keep the owner password and the recovery code safe; they cannot be recovered by anyone else.</p>

      <h2>Changes</h2>
      <p>These terms may change with new versions. The date at the top shows the latest change.</p>
    </LegalPage>
  );
}
