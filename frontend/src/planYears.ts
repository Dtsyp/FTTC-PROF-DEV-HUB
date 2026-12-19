export const planUrl = (id: string) => '/plans?plan=' + encodeURIComponent(id);
export const yearName = (year: number | null) => year ? `${year}/${year + 1}` : 'Год не указан';
export const compareUrl = (plan: string, from: string, to: string) =>
  '/plans?' + new URLSearchParams({ plan, from, to });

export function isComparison(search: string) {
  const params = new URLSearchParams(search);
  return params.has('from') || params.has('to');
}
