import { useId } from "react";

export const useFieldId = () => `field-${useId()}`;
