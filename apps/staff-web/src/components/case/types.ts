export type CaseDetail = {
  id: string;
  reference: string;
  template_id: string;
  status: string;
  my_role: string | null;
  bundesland: string | null;
  created_at: string;
  closed_at: string | null;
  purge_after: string | null;
  participants: { token: string; entity_type: string; role: string | null; origin: string }[];
  invitations: {
    id: string;
    recipient: string;
    channel: string;
    expires_at: string;
    revoked: boolean;
    submitted: boolean;
  }[];
};

export type Deadline = {
  title: string;
  basis: string;
  end: string;
  end_text: string;
  remaining_days: number;
  urgent: boolean;
  expired: boolean;
  warnings: string[];
  steps: string[];
  note: string;
};

export type Alert = { id: string; kind: string; due_date: string | null; acknowledged_at: string | null };
