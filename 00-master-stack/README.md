# Master Stack para Procesamiento de Audio/Video

Este stack maestro se encarga de orquestar el despliegue de todos los stacks del proyecto de procesamiento de audio/video con embeddings. El despliegue se realiza en orden numérico, asegurando que cada stack espere a que el anterior se complete antes de iniciar su despliegue.

## Arquitectura

El stack maestro utiliza recursos personalizados de AWS CDK para desplegar cada uno de los stacks en el siguiente orden:

1. **01-ecs-cluster**: Despliega el cluster de ECS necesario para el procesamiento de video
2. **02-aurora-pg-vector**: Configura la base de datos Aurora PostgreSQL con pgvector
3. **03-audio-video-workflow**: Implementa el flujo de trabajo principal para procesamiento de audio y video
4. **04-retrieval**: Despliega la funcionalidad de recuperación y búsqueda

## Comunicación entre Stacks

Los stacks se comunican entre sí mediante parámetros almacenados en AWS Systems Manager Parameter Store. En el código de los módulos 01 a 04, los parámetros usan el prefijo `/videopgvector/` (por ejemplo `/videopgvector/ecs-vpc-id`, `/videopgvector/cluster_arn`). Los módulos 02, 03 y 04 leen esos parámetros al sintetizar, por eso 01 debe estar desplegado antes que 02 y 03.

## Prerrequisito: el paquete `lib/`

`app.py` importa `from lib.master_stack import MasterStack`, pero `lib/` está en el `.gitignore` de la raíz del repositorio y no está en el repo. Si falta, `cdk synth` falla con `ModuleNotFoundError: No module named 'lib'`. Provee ese paquete (`lib/master_stack.py`) o despliega los módulos 01 a 04 uno por uno, en orden. El stack se llama `AudioVideoEmbeddingsMasterStack` y usa `CDK_DEFAULT_ACCOUNT` y `CDK_DEFAULT_REGION` del entorno de CDK (por ejemplo con `AWS_PROFILE=<your-profile>`).

## Despliegue

Para desplegar toda la solución, simplemente ejecute:

```bash
cd 00-master-stack
cdk deploy
```

Este comando desplegará automáticamente todos los stacks en el orden correcto, manejando las dependencias y pasando los valores necesarios entre ellos.

## Eliminación

Para eliminar toda la infraestructura, ejecute:

```bash
cd 00-master-stack
cdk destroy
```

Esto eliminará todos los stacks en orden inverso, asegurando una limpieza adecuada de los recursos.
