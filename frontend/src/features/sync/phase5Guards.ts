import {
  FORBIDDEN_PRIVILEGE_OVERRIDE_KEYS,
  FORBIDDEN_UI_EVENT_COMMAND_KEYS,
  hasForbiddenUiEventCommandFields,
  sanitizeOutgoingClientMessage,
} from '../../protocol/websocket.ts';

export {
  FORBIDDEN_PRIVILEGE_OVERRIDE_KEYS,
  FORBIDDEN_UI_EVENT_COMMAND_KEYS,
  hasForbiddenUiEventCommandFields,
  sanitizeOutgoingClientMessage,
};

export type FormValidationCode =
  | 'EMPTY_INPUT'
  | 'OFFLINE'
  | 'DUPLICATE_IN_FLIGHT'
  | 'VALIDATION_ERROR'
  | 'FORBIDDEN_FIELD';

export interface FormValidationResult {
  valid: boolean;
  code?: FormValidationCode;
  error?: string;
}

/**
 * Finds forbidden privilege/policy/identity keys in an outgoing client payload.
 * Allows declarative node metadata inside `workflow_custom_node_register.contract`.
 */
export function findForbiddenPrivilegeFields(payload: Record<string, unknown>): string[] {
  const found: string[] = [];
  const msgType = typeof payload.type === 'string' ? payload.type : '';

  for (const key of Object.keys(payload)) {
    if (FORBIDDEN_PRIVILEGE_OVERRIDE_KEYS.has(key)) {
      found.push(key);
    }
  }

  if (
    msgType !== 'workflow_custom_node_register' &&
    payload.payload &&
    typeof payload.payload === 'object' &&
    !Array.isArray(payload.payload)
  ) {
    const nested = payload.payload as Record<string, unknown>;
    for (const key of Object.keys(nested)) {
      if (FORBIDDEN_PRIVILEGE_OVERRIDE_KEYS.has(key)) {
        found.push(`payload.${key}`);
      }
    }
  }

  return found;
}

export function validateChatPromptSubmission(params: {
  text: string;
  attachmentsCount: number;
  isConnected: boolean;
  isSubmitting?: boolean;
}): FormValidationResult {
  if (params.isSubmitting) {
    return {
      valid: false,
      code: 'DUPLICATE_IN_FLIGHT',
      error: 'Aguardar conclusão do envio anterior antes de submeter novamente.',
    };
  }
  if (!params.text.trim() && params.attachmentsCount === 0) {
    return {
      valid: false,
      code: 'EMPTY_INPUT',
      error: 'Escreve uma instrução ou anexa pelo menos um ficheiro.',
    };
  }
  if (!params.isConnected) {
    return {
      valid: false,
      code: 'OFFLINE',
      error: 'Sem ligação ao servidor JARVIS. A tua mensagem foi preservada para quando a ligação voltar.',
    };
  }
  return { valid: true };
}

export function validateDashboardPromptSubmission(params: {
  text: string;
  isConnected: boolean;
  isSubmitting?: boolean;
}): FormValidationResult {
  if (params.isSubmitting) {
    return {
      valid: false,
      code: 'DUPLICATE_IN_FLIGHT',
      error: 'Pedido já está a ser enviado.',
    };
  }
  if (!params.text.trim()) {
    return {
      valid: false,
      code: 'EMPTY_INPUT',
      error: 'Descreve o pedido ou tarefa para enviar ao JARVIS.',
    };
  }
  if (!params.isConnected) {
    return {
      valid: false,
      code: 'OFFLINE',
      error: 'Sem ligação ao runtime JARVIS. Verifica o estado do transporte antes de executar.',
    };
  }
  return { valid: true };
}

export function validateWorkflowStartForm(params: {
  name: string;
  description: string;
  isConnected?: boolean;
  inFlight?: boolean;
}): FormValidationResult {
  if (params.inFlight) {
    return {
      valid: false,
      code: 'DUPLICATE_IN_FLIGHT',
      error: 'Pedido de criação de workflow já está em curso.',
    };
  }
  if (params.isConnected === false) {
    return {
      valid: false,
      code: 'OFFLINE',
      error: 'Sem ligação ao runtime JARVIS. Liga-te antes de criar um workflow.',
    };
  }
  if (!params.name.trim() || !params.description.trim()) {
    return {
      valid: false,
      code: 'EMPTY_INPUT',
      error: 'Preenche o nome e a descrição do objetivo do Workflow.',
    };
  }
  return { valid: true };
}

export function validateNlModifySubmission(params: {
  workflowId: string;
  instruction: string;
  isConnected?: boolean;
  inFlight?: boolean;
}): FormValidationResult {
  if (params.inFlight) {
    return {
      valid: false,
      code: 'DUPLICATE_IN_FLIGHT',
      error: 'Pedido de modificação já está em processamento.',
    };
  }
  if (params.isConnected === false) {
    return {
      valid: false,
      code: 'OFFLINE',
      error: 'Sem ligação ao runtime JARVIS. Não é possível modificar o workflow offline.',
    };
  }
  if (!params.workflowId.trim()) {
    return {
      valid: false,
      code: 'VALIDATION_ERROR',
      error: 'Nenhum workflow selecionado para modificação.',
    };
  }
  if (!params.instruction.trim()) {
    return {
      valid: false,
      code: 'EMPTY_INPUT',
      error: 'Descreve a alteração pretendida em linguagem natural.',
    };
  }
  return { valid: true };
}

export function validateMissionIntentSubmission(params: {
  missionId: string;
  text: string;
  isConnected: boolean;
  inFlight?: boolean;
}): FormValidationResult {
  if (params.inFlight) {
    return {
      valid: false,
      code: 'DUPLICATE_IN_FLIGHT',
      error: 'Já existe uma operação de intenção em curso.',
    };
  }
  if (!params.missionId.trim()) {
    return {
      valid: false,
      code: 'VALIDATION_ERROR',
      error: 'Identificador de missão inválido.',
    };
  }
  if (!params.text.trim()) {
    return {
      valid: false,
      code: 'EMPTY_INPUT',
      error: 'Escreve a alteração de objetivo antes de analisar.',
    };
  }
  if (!params.isConnected) {
    return {
      valid: false,
      code: 'OFFLINE',
      error: 'Sem ligação ao servidor JARVIS. Análise e aplicação de intenção requerem ligação ativa.',
    };
  }
  return { valid: true };
}
