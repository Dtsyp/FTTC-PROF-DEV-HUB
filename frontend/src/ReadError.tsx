import { Alert, Button } from 'antd';
import { errorMessage } from './session';

export function ReadError({ error, retry }: { error: unknown; retry: () => void }) {
  return <Alert type="error" role="alert" title={errorMessage(error)}
    action={<Button onClick={retry}>Повторить запрос</Button>} />;
}
